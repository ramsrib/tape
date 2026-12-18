import AppKit

/// Native settings window. Writes go through `tape config set --stdin` /
/// `remove-profile` — the engine owns the config file; this window never
/// edits toml itself.
///
/// Two ideas kept visibly apart: **Current profile** (the one recordings
/// use — backed by `default_profile` in config.toml, same as the CLI and
/// menu bar's Profile submenu) and the **Profiles** list (edit any profile
/// without changing which one is current).
///
/// Profile fields are not hardcoded: each backend's manifest (from
/// `tape config --json` → backends) declares its fields, and the details
/// pane renders exactly those. A new backend plugin brings its own UI.
final class SettingsWindowController: NSWindowController,
                                      NSTableViewDataSource, NSTableViewDelegate {
    private let notesPathLabel = NSTextField(labelWithString: "")
    private let daysField = NSTextField(string: "7")
    private let daysStepper = NSStepper()
    private let offlineAecCheck = NSButton(checkboxWithTitle: "Offline echo cancellation",
                                           target: nil, action: nil)
    private let aecCheck = NSButton(checkboxWithTitle: "Hardware echo cancellation (experimental)",
                                    target: nil, action: nil)
    private let currentPopup = NSPopUpButton()
    private let table = NSTableView()
    private let removeButton = NSButton(title: "", target: nil, action: nil)
    private let backendPopup = NSPopUpButton()
    private let fieldsHost = NSStackView()      // holds the per-backend grid
    private var fieldControls: [String: NSControl] = [:]

    var onChange: (([(String, String)]) -> Void)?  // [(key, value)] → one `tape config set --stdin`
    var onRemoveProfile: ((String) -> Void)?       // → tape config remove-profile
    var onSelectCurrent: ((String) -> Void)?       // active profile changed
    var onEditFile: (() -> Void)?

    private var profiles: [String: ProfileDetail] = [:]
    private var backends: [String: BackendManifest] = [:]
    private var currentProfileName: String = "local"
    private var renderedProfileName: String?
    private var names: [String] { profiles.keys.sorted() }
    private var backendNames: [String] {
        backends.keys.sorted { a, b in a == "local" ? true : b == "local" ? false : a < b }
    }
    private var editing: String? {
        table.selectedRow >= 0 && table.selectedRow < names.count ? names[table.selectedRow] : nil
    }

    private let fieldWidth: CGFloat = 250

    init() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 580, height: 460),
            styleMask: [.titled, .closable], backing: .buffered, defer: false)
        window.title = "tape Settings"
        window.isReleasedWhenClosed = false
        super.init(window: window)

        // ── General ─────────────────────────────────────────────────
        notesPathLabel.lineBreakMode = .byTruncatingMiddle
        notesPathLabel.widthAnchor.constraint(equalToConstant: fieldWidth - 90).isActive = true
        let chooseButton = NSButton(title: "Choose…", target: self, action: #selector(chooseFolder))
        let notesRow = NSStackView(views: [notesPathLabel, chooseButton])
        notesRow.spacing = 8

        daysField.alignment = .right
        daysField.widthAnchor.constraint(equalToConstant: 48).isActive = true
        daysField.target = self
        daysField.action = #selector(daysEdited)
        daysStepper.minValue = 1
        daysStepper.maxValue = 365
        daysStepper.target = self
        daysStepper.action = #selector(daysStepped)
        let daysRow = NSStackView(views: [daysField, daysStepper, NSTextField(labelWithString: "days")])
        daysRow.spacing = 4

        offlineAecCheck.target = self
        offlineAecCheck.action = #selector(offlineAecToggled)
        offlineAecCheck.toolTip = "Removes far-side speaker bleed from the recorded mic at finalize "
            + "(libspeexdsp) without touching the live call."

        aecCheck.target = self
        aecCheck.action = #selector(aecToggled)
        aecCheck.toolTip = "Off by default: live voice processing alters the shared microphone "
            + "and degraded call quality on the Mac's speakers. Offline echo cancellation "
            + "and text crosstalk filtering handle speaker bleed at finalize instead."

        let general = grid([[label("Notes folder:"), notesRow],
                            [label("Keep audio:"), daysRow],
                            [NSGridCell.emptyContentView, offlineAecCheck],
                            [NSGridCell.emptyContentView, aecCheck]], labelWidth: 100)

        // ── Profiles ────────────────────────────────────────────────
        currentPopup.target = self
        currentPopup.action = #selector(currentPicked)
        currentPopup.widthAnchor.constraint(equalToConstant: 180).isActive = true
        let hint = NSTextField(labelWithString: "used for new recordings (CLI + menu bar)")
        hint.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        hint.textColor = .secondaryLabelColor
        let currentRow = NSStackView(views: [currentPopup, hint])
        currentRow.spacing = 8
        let current = grid([[label("Current profile:"), currentRow]], labelWidth: 100)

        table.addTableColumn(NSTableColumn(identifier: NSUserInterfaceItemIdentifier("name")))
        table.headerView = nil
        table.dataSource = self
        table.delegate = self
        table.allowsEmptySelection = false
        table.focusRingType = .none
        table.rowHeight = 24
        table.style = .plain
        let scroll = NSScrollView()
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.scrollerStyle = .overlay
        scroll.borderType = .bezelBorder
        scroll.focusRingType = .none
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scroll.widthAnchor.constraint(equalToConstant: 150).isActive = true
        scroll.heightAnchor.constraint(equalToConstant: 150).isActive = true

        let addButton = NSButton(image: NSImage(named: NSImage.addTemplateName)!,
                                 target: self, action: #selector(newProfile))
        removeButton.image = NSImage(named: NSImage.removeTemplateName)
        removeButton.target = self
        removeButton.action = #selector(removeProfile)
        for b in [addButton, removeButton] {
            b.bezelStyle = .smallSquare
            b.widthAnchor.constraint(equalToConstant: 28).isActive = true
            b.heightAnchor.constraint(equalToConstant: 22).isActive = true
        }
        addButton.toolTip = "New profile"
        removeButton.toolTip = "Remove profile"
        let listButtons = NSStackView(views: [addButton, removeButton])
        listButtons.spacing = -1
        let list = NSStackView(views: [scroll, listButtons])
        list.orientation = .vertical
        list.alignment = .leading
        list.spacing = 6

        backendPopup.target = self
        backendPopup.action = #selector(backendPicked)
        backendPopup.widthAnchor.constraint(equalToConstant: fieldWidth).isActive = true
        fieldsHost.orientation = .vertical
        fieldsHost.alignment = .leading
        fieldsHost.spacing = 0
        let details = NSStackView(views: [grid([[label("Backend:"), backendPopup]], labelWidth: 72),
                                          fieldsHost])
        details.orientation = .vertical
        details.alignment = .leading
        details.spacing = 10

        // Wrap the details so the horizontal stack can't stretch it to the
        // list's height (which pushed fields to the bottom): top-pinned,
        // bottom free.
        let detailsWrap = NSView()
        detailsWrap.translatesAutoresizingMaskIntoConstraints = false
        details.translatesAutoresizingMaskIntoConstraints = false
        detailsWrap.addSubview(details)
        NSLayoutConstraint.activate([
            details.topAnchor.constraint(equalTo: detailsWrap.topAnchor),
            details.leadingAnchor.constraint(equalTo: detailsWrap.leadingAnchor),
            details.trailingAnchor.constraint(equalTo: detailsWrap.trailingAnchor),
            details.bottomAnchor.constraint(lessThanOrEqualTo: detailsWrap.bottomAnchor),
        ])
        let editor = NSStackView(views: [list, detailsWrap])
        editor.alignment = .top
        editor.spacing = 20

        let profilesStack = NSStackView(views: [current, editor])
        profilesStack.orientation = .vertical
        profilesStack.alignment = .leading
        profilesStack.spacing = 14

        // ── Footer ──────────────────────────────────────────────────
        let editButton = NSButton(title: "Edit config file…", target: self, action: #selector(editFile))
        editButton.controlSize = .small
        editButton.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        editButton.toolTip = "Anything beyond these controls lives in ~/.tape/config.toml"

        let generalBox = box("General", general)
        let profilesBox = box("Profiles", profilesStack)
        let footerSpacer = NSView()
        footerSpacer.setContentHuggingPriority(.init(1), for: .horizontal)
        let footer = NSStackView(views: [footerSpacer, editButton])
        footer.spacing = 0
        let root = NSStackView(views: [generalBox, profilesBox, footer])
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 14
        root.translatesAutoresizingMaskIntoConstraints = false
        generalBox.widthAnchor.constraint(equalTo: profilesBox.widthAnchor).isActive = true
        footer.widthAnchor.constraint(equalTo: profilesBox.widthAnchor).isActive = true

        let container = NSView()
        container.addSubview(root)
        NSLayoutConstraint.activate([
            root.topAnchor.constraint(equalTo: container.topAnchor, constant: 16),
            root.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 20),
            root.trailingAnchor.constraint(equalTo: container.trailingAnchor, constant: -20),
            root.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -16),
        ])
        window.contentView = container
    }

    required init?(coder: NSCoder) { fatalError() }

    // MARK: layout helpers

    private func label(_ text: String) -> NSTextField {
        let l = NSTextField(labelWithString: text)
        l.alignment = .right
        return l
    }

    private func grid(_ rows: [[NSView]], labelWidth: CGFloat) -> NSGridView {
        let g = NSGridView(views: rows)
        g.rowSpacing = 10
        g.columnSpacing = 8
        g.column(at: 0).xPlacement = .trailing
        g.column(at: 0).width = labelWidth
        g.rowAlignment = .none
        g.yPlacement = .center
        return g
    }

    /// NSBox with Auto Layout content: pin, don't assign.
    private func box(_ title: String, _ content: NSView) -> NSBox {
        let b = NSBox()
        b.title = title
        b.titleFont = .boldSystemFont(ofSize: NSFont.smallSystemFontSize)
        b.translatesAutoresizingMaskIntoConstraints = false
        content.translatesAutoresizingMaskIntoConstraints = false
        b.contentView!.addSubview(content)
        NSLayoutConstraint.activate([
            content.topAnchor.constraint(equalTo: b.contentView!.topAnchor, constant: 10),
            content.leadingAnchor.constraint(equalTo: b.contentView!.leadingAnchor, constant: 12),
            content.trailingAnchor.constraint(lessThanOrEqualTo: b.contentView!.trailingAnchor, constant: -12),
            content.bottomAnchor.constraint(equalTo: b.contentView!.bottomAnchor, constant: -12),
        ])
        return b
    }

    private func fitWindow() {
        guard let window, let content = window.contentView else { return }
        content.layoutSubtreeIfNeeded()
        window.setContentSize(content.fittingSize)
    }

    // MARK: data in

    func show(notesDir: String, retentionDays: Int, aec: Bool, offlineAec: Bool,
              profiles: [String: ProfileDetail], backends: [String: BackendManifest],
              currentProfile: String) {
        refresh(notesDir: notesDir, retentionDays: retentionDays, aec: aec, offlineAec: offlineAec,
                profiles: profiles, backends: backends, currentProfile: currentProfile,
                select: editing ?? currentProfile)
        window?.center()
        showWindow(nil)
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    /// Refresh after the engine reloaded config (e.g. a profile was added or a write failed).
    func refresh(notesDir: String, retentionDays: Int, aec: Bool, offlineAec: Bool,
                 profiles: [String: ProfileDetail], backends: [String: BackendManifest],
                 currentProfile: String, select: String? = nil) {
        notesPathLabel.stringValue = (notesDir as NSString).abbreviatingWithTildeInPath
        if !isEditingDaysField {
            daysField.integerValue = retentionDays
            daysStepper.integerValue = retentionDays
        }
        offlineAecCheck.state = offlineAec ? .on : .off
        aecCheck.state = aec ? .on : .off

        let target = select ?? editing ?? currentProfile
        self.profiles = profiles
        self.backends = backends
        self.currentProfileName = currentProfile
        currentPopup.removeAllItems()
        currentPopup.addItems(withTitles: names)
        currentPopup.selectItem(withTitle: currentProfile)
        if !isEditingField {
            backendPopup.removeAllItems()
            for name in backendNames {
                backendPopup.addItem(withTitle: backends[name]?.label ?? name)
                backendPopup.lastItem?.representedObject = name
            }
            table.reloadData()
            if let row = names.firstIndex(of: target) ?? (names.isEmpty ? nil : 0) {
                table.selectRowIndexes([row], byExtendingSelection: false)
            }
            renderDetails()
        } else {
            updateRemoveButton(for: renderedProfileName ?? editing)
        }
    }

    // MARK: table

    func numberOfRows(in tableView: NSTableView) -> Int { names.count }
    func tableView(_ tableView: NSTableView, objectValueFor tableColumn: NSTableColumn?,
                   row: Int) -> Any? { names[row] }
    func tableViewSelectionDidChange(_ notification: Notification) { renderDetails() }

    // MARK: details, driven by the backend manifest

    private func updateRemoveButton(for name: String?) {
        guard let name else {
            removeButton.isEnabled = false
            removeButton.toolTip = "Remove profile"
            return
        }
        if name == "local" {
            removeButton.isEnabled = false
            removeButton.toolTip = "The built-in local profile cannot be removed"
        } else if name == currentProfileName {
            removeButton.isEnabled = false
            removeButton.toolTip = "Switch Current profile before removing “\(name)”"
        } else {
            removeButton.isEnabled = true
            removeButton.toolTip = "Remove profile"
        }
    }

    private func renderDetails() {
        fieldsHost.views.forEach { fieldsHost.removeView($0) }
        fieldControls = [:]
        guard let name = editing, let detail = profiles[name] else {
            renderedProfileName = nil
            backendPopup.isEnabled = false
            updateRemoveButton(for: nil)
            fitWindow()
            return
        }
        renderedProfileName = name
        let backend = detail.backend
        if let index = backendNames.firstIndex(of: backend) { backendPopup.selectItem(at: index) }
        // The built-in local profile is the safe fallback: fixed backend, not removable.
        backendPopup.isEnabled = name != "local"
        updateRemoveButton(for: name)

        var rows: [[NSView]] = []
        for field in backends[backend]?.fields ?? [] {
            let key = field.key
            let title = field.label
            let value: JSONValue? = key == "model" ? .string(detail.model) : detail.options[key]
            switch field.type {
            case "bool":
                let check = NSButton(checkboxWithTitle: title, target: self,
                                     action: #selector(fieldChanged(_:)))
                check.identifier = NSUserInterfaceItemIdentifier(key)
                let isOn = value?.boolValue ?? field.defaultValue?.boolValue ?? false
                check.state = isOn ? .on : .off
                fieldControls[key] = check
                rows.append([NSGridCell.emptyContentView, check])
            case "secret":
                let text = NSSecureTextField(string: value?.stringValue ?? "")
                configureTextField(text, field: field)
                fieldControls[key] = text
                rows.append([label("\(title):"), text])
            default:
                let text = NSTextField(string: value?.stringValue ?? "")
                configureTextField(text, field: field)
                fieldControls[key] = text
                rows.append([label("\(title):"), text])
            }
        }
        if !rows.isEmpty { fieldsHost.addView(grid(rows, labelWidth: 72), in: .top) }
        fitWindow()
    }

    private func configureTextField(_ text: NSTextField, field: BackendField) {
        text.identifier = NSUserInterfaceItemIdentifier(field.key)
        text.placeholderString = field.placeholder
            ?? field.defaultValue?.stringValue.map { "default: \($0)" }
        text.widthAnchor.constraint(equalToConstant: fieldWidth).isActive = true
        text.target = self
        text.action = #selector(fieldChanged(_:))
        if let help = field.help { text.toolTip = help }
    }

    private func set(_ key: String, _ value: String) {
        guard let name = renderedProfileName ?? editing else { return }
        onChange?([("profiles.\(name).\(key)", value)])
    }

    /// Is the user mid-edit in one of the detail fields? Then a refresh must
    /// not tear the controls down under them.
    private var isEditingField: Bool {
        guard let editor = window?.firstResponder as? NSTextView,
              let field = editor.delegate as? NSTextField else { return false }
        return fieldControls.values.contains { $0 === field }
    }

    private var isEditingDaysField: Bool {
        guard let editor = window?.firstResponder as? NSTextView,
              let field = editor.delegate as? NSTextField else { return false }
        return field === daysField
    }

    // MARK: actions

    @objc private func fieldChanged(_ sender: NSControl) {
        guard let key = sender.identifier?.rawValue else { return }
        if let check = sender as? NSButton {
            set(key, check.state == .on ? "true" : "false")
        } else {
            let value = sender.stringValue.trimmingCharacters(in: .whitespaces)
            set(key, value)  // blank clears the option (engine drops blanks)
        }
    }

    @objc private func currentPicked() {
        guard let title = currentPopup.titleOfSelectedItem else { return }
        currentProfileName = title
        updateRemoveButton(for: editing)
        onSelectCurrent?(title)
    }

    @objc private func backendPicked() {
        guard let name = editing,
              let backend = backendPopup.selectedItem?.representedObject as? String else { return }
        // The engine prunes options the new backend doesn't declare and sets
        // its default model; mirror that locally until the reload lands.
        set("backend", backend)
        let fields = backends[backend]?.fields ?? []
        let model = fields.first(where: { $0.key == "model" })?.defaultValue?.stringValue ?? ""
        profiles[name] = ProfileDetail(backend: backend, model: model, options: [:])
        renderDetails()
    }

    @objc private func newProfile() {
        let alert = NSAlert()
        alert.messageText = "New profile"
        alert.informativeText = "A name like interviews or standups. Pick its backend and "
            + "fields, then choose it as Current profile when you want it used."
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 220, height: 24))
        alert.accessoryView = field
        alert.addButton(withTitle: "Create")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let name = field.stringValue.trimmingCharacters(in: .whitespaces)
            .lowercased().replacingOccurrences(of: " ", with: "-")
        // Same grammar the engine enforces — validate here so the failure is
        // a dialog, not a log line.
        guard name.range(of: "^[a-z0-9_-]+$", options: .regularExpression) != nil else {
            let bad = NSAlert()
            bad.messageText = "Profile names use letters, digits, - and _ only"
            bad.runModal()
            return
        }
        guard profiles[name] == nil else { return }
        // A second profile usually means a second backend: start on the first
        // non-local one, with its declared defaults — one atomic write.
        let backend = backendNames.first(where: { $0 != "local" }) ?? "local"
        var model = ""
        var options: [String: JSONValue] = [:]
        var pairs = [("profiles.\(name).backend", backend)]
        for f in backends[backend]?.fields ?? [] {
            guard let def = f.defaultValue, let rendered = def.stringValue else { continue }
            pairs.append(("profiles.\(name).\(f.key)", rendered))
            if f.key == "model" { model = rendered } else { options[f.key] = def }
        }
        onChange?(pairs)
        profiles[name] = ProfileDetail(backend: backend, model: model, options: options)
        currentPopup.removeAllItems()
        currentPopup.addItems(withTitles: names)
        currentPopup.selectItem(withTitle: currentProfileName)
        table.reloadData()
        if let row = names.firstIndex(of: name) {
            table.selectRowIndexes([row], byExtendingSelection: false)
        }
        renderDetails()
    }

    @objc private func removeProfile() {
        guard let name = editing, name != "local", name != currentProfileName else { return }
        let alert = NSAlert()
        alert.messageText = "Remove profile “\(name)”?"
        alert.informativeText = "Its settings (including any API key) are deleted from the config file."
        alert.addButton(withTitle: "Remove")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        profiles.removeValue(forKey: name)
        onRemoveProfile?(name)
        currentPopup.removeAllItems()
        currentPopup.addItems(withTitles: names)
        currentPopup.selectItem(withTitle: currentProfileName)
        table.reloadData()
        if !names.isEmpty { table.selectRowIndexes([0], byExtendingSelection: false) }
        renderDetails()
    }

    @objc private func offlineAecToggled() {
        onChange?([("offline_aec", offlineAecCheck.state == .on ? "true" : "false")])
    }

    @objc private func aecToggled() {
        onChange?([("aec", aecCheck.state == .on ? "true" : "false")])
    }

    @objc private func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.prompt = "Save Notes Here"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        notesPathLabel.stringValue = (url.path as NSString).abbreviatingWithTildeInPath
        onChange?([("notes_dir", url.path)])
    }

    @objc private func daysStepped() {
        daysField.integerValue = daysStepper.integerValue
        onChange?([("retention_days", String(daysStepper.integerValue))])
    }

    @objc private func daysEdited() {
        let days = max(1, min(365, daysField.integerValue))
        daysField.integerValue = days
        daysStepper.integerValue = days
        onChange?([("retention_days", String(days))])
    }

    @objc private func editFile() { onEditFile?() }
}
