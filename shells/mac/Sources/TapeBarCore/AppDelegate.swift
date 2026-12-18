import AppKit
import Foundation
import ServiceManagement

public final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private var statusItem: NSStatusItem!
    private var statusLine: NSMenuItem!
    private var recordItem: NSMenuItem!
    private var stopItem: NSMenuItem!
    private var profileMenu: NSMenu!
    private var openLastNoteItem: NSMenuItem!

    private var config: EngineConfig?
    private var configLoaded = false
    private var engineMissing = false
    private var configModified: Date?
    /// Monotonic generation guarding async engineQueue config reads/writes.
    private var configGeneration = 0
    /// Optimistic UI value while `default_profile` is being written to config.toml.
    private var pendingProfile: String?
    private var selectedProfile: String {
        pendingProfile ?? config?.defaultProfile ?? "local"
    }

    /// The recording in progress. Stopping one moves its process to
    /// `finishing` while it transcribes, so the next can start at once.
    private struct Recording {
        let process: Process
        let output: RecordOutput
        let source: String
        let profile: String
        let started: Date
    }
    private var recording: Recording?
    private var startingRecording = false
    private var finishing: [ObjectIdentifier: Recording] = [:]
    private var elapsedTimer: Timer?
    private var lastNotePath: String?
    private lazy var settingsController: SettingsWindowController = {
        let c = SettingsWindowController()
        c.onChange = { [weak self] pairs in
            self?.setConfig(pairs)
        }
        c.onEditFile = { [weak self] in self?.openConfigFile() }
        c.onSelectCurrent = { [weak self] name in
            self?.changeDefaultProfile(name)
        }
        c.onRemoveProfile = { [weak self] name in
            self?.runEngine(["config", "remove-profile", name])
        }
        return c
    }()

    // Detection: an allowlisted app must hold a hot mic this long before we
    // record (debounces app-launch mic checks), and go cold this long before
    // a detected recording auto-stops.
    private static let recordAfter: TimeInterval = 10
    private static let stopAfterColdPolls = 5  // × pollInterval ≈ 10 s
    private static let pollInterval: TimeInterval = 2
    private var detectionTimer: Timer?
    private var candidates: [String: Date] = [:]
    private var detectionApp: String?  // matched allowlist prefix, when started via detection
    private var coldPolls = 0
    private var autoRecord: Bool {
        get { UserDefaults.standard.object(forKey: "detect") as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: "detect") }
    }

    public func applicationDidFinishLaunching(_ notification: Notification) {
        installEditMenu()
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.imagePosition = .imageLeading
        statusItem.button?.font = .monospacedDigitSystemFont(ofSize: NSFont.systemFontSize,
                                                             weight: .regular)
        let menu = NSMenu()
        menu.delegate = self
        menu.autoenablesItems = false

        statusLine = NSMenuItem(title: "Ready", action: nil, keyEquivalent: "")
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        menu.addItem(.separator())

        // The top slot always *starts* a recording — Record Now, or Start New
        // Recording mid-recording — and stopping is a separate item. A click
        // from habit can split a note but never leave a meeting unrecorded:
        // when one slot toggled, a reflex "Record Now" stopped a forgotten
        // recording and the interview that followed went unrecorded (2026-09-30).
        recordItem = NSMenuItem(title: "Record Now",
                                action: #selector(recordNow), keyEquivalent: "")
        recordItem.target = self
        menu.addItem(recordItem)
        stopItem = NSMenuItem(title: "Stop Recording",
                              action: #selector(stopRecording), keyEquivalent: "")
        stopItem.target = self
        menu.addItem(stopItem)
        menu.addItem(.separator())

        openLastNoteItem = NSMenuItem(title: "Open Last Note",
                                      action: #selector(openLastNote), keyEquivalent: "")
        openLastNoteItem.target = self
        openLastNoteItem.isEnabled = false
        menu.addItem(openLastNoteItem)

        let openNotes = NSMenuItem(title: "Open Notes Folder",
                                   action: #selector(openNotesFolder), keyEquivalent: "")
        openNotes.target = self
        menu.addItem(openNotes)
        menu.addItem(.separator())

        profileMenu = NSMenu()
        let profileItem = NSMenuItem(title: "Profile", action: nil, keyEquivalent: "")
        menu.addItem(profileItem)
        menu.setSubmenu(profileMenu, for: profileItem)

        let settings = NSMenuItem(title: "Settings…",
                                  action: #selector(openSettings), keyEquivalent: "")
        settings.target = self
        menu.addItem(settings)

        let auto = NSMenuItem(title: "Auto-record Meetings",
                              action: #selector(toggleAutoRecord(_:)), keyEquivalent: "")
        auto.target = self
        auto.state = autoRecord ? .on : .off
        menu.addItem(auto)

        let login = NSMenuItem(title: "Launch at Login",
                               action: #selector(toggleLoginItem(_:)), keyEquivalent: "")
        login.target = self
        login.state = SMAppService.mainApp.status == .enabled ? .on : .off
        menu.addItem(login)
        menu.addItem(.separator())

        menu.addItem(NSMenuItem(title: "Quit tape", action: #selector(quit), keyEquivalent: ""))
        statusItem.menu = menu

        render()
        reloadConfig()
        // Dev aid: TAPEBAR_OPEN_SETTINGS=1 opens the window on launch (screenshots).
        if ProcessInfo.processInfo.environment["TAPEBAR_OPEN_SETTINGS"] != nil {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { [weak self] in self?.openSettings() }
        }
        detectionTimer = Timer.scheduledTimer(withTimeInterval: Self.pollInterval,
                                              repeats: true) { [weak self] _ in
            self?.detectTick()
        }
    }

    /// A menu-bar-only app has no main menu, and on macOS ⌘V/⌘C/⌘A *are*
    /// the Edit menu items — without one, no text field in the app can
    /// paste. The menu is never shown; it only routes the shortcuts.
    private func installEditMenu() {
        let main = NSMenu()
        let editItem = NSMenuItem()
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)),
                     keyEquivalent: "a")
        main.addItem(editItem)
        main.setSubmenu(edit, for: editItem)
        NSApp.mainMenu = main
    }

    // Reload settings when the config file changed since we last read it —
    // no explicit reload action needed after editing Settings.
    public func menuWillOpen(_ menu: NSMenu) {
        let mtime = (try? FileManager.default.attributesOfItem(atPath: configPath.path)[.modificationDate]) as? Date
        if mtime != configModified {
            configModified = mtime
            reloadConfig()
        }
    }

    private func reloadConfig() {
        configGeneration += 1
        let gen = configGeneration
        engineQueue.async { [weak self] in
            let loaded = loadEngineConfig()
            DispatchQueue.main.async {
                self?.applyLoadedConfig(loaded, generation: gen)
            }
        }
    }

    private func applyLoadedConfig(_ loaded: EngineConfig?, generation: Int) {
        guard generation == configGeneration else { return }
        config = loaded
        configLoaded = true
        engineMissing = loaded == nil
        pendingProfile = nil
        rebuildProfileMenu()
        render()
        if let loaded, settingsController.window?.isVisible == true {
            settingsController.refresh(notesDir: loaded.notesDir,
                                       retentionDays: loaded.retentionDays,
                                       aec: loaded.aec,
                                       offlineAec: loaded.offlineAec,
                                       profiles: loaded.profiles,
                                       backends: loaded.backends,
                                       currentProfile: selectedProfile)
        }
    }

    private func rebuildProfileMenu() {
        profileMenu.removeAllItems()
        for name in config?.profileNames ?? ["local"] {
            let item = NSMenuItem(title: name, action: #selector(selectProfile(_:)),
                                  keyEquivalent: "")
            item.target = self
            item.state = name == selectedProfile ? .on : .off
            profileMenu.addItem(item)
        }
    }

    private func render() {
        recordItem.isEnabled = configLoaded && !engineMissing && !startingRecording
        if let recording {
            let elapsed = Self.elapsed(since: recording.started)
            recordItem.title = "Start New Recording"
            recordItem.toolTip = "Saves this recording as its own note and starts "
                + "the next one — for back-to-back meetings."
            stopItem.isHidden = false
            statusLine.title = "● Recording \(elapsed) (\(recording.source)) — \(recording.profile)"
            setIcon(MenuBarIcon.image(.recording), "tape: recording, \(elapsed)")
            statusItem.button?.title = " \(elapsed)"
            return
        }
        recordItem.title = "Record Now"
        recordItem.toolTip = "For meetings tape can't detect — no meeting app "
            + "holding the mic. Records everything; the note sorts out who spoke where."
        stopItem.isHidden = true
        statusItem.button?.title = ""
        if engineMissing {
            statusLine.title = "engine unavailable — see ~/Library/Logs/tapebar.log"
            setIcon(NSImage(systemSymbolName: "exclamationmark.circle",
                            accessibilityDescription: "tape: engine unavailable"),
                    "tape: engine unavailable")
        } else if !finishing.isEmpty {
            statusLine.title = "Transcribing…"
            setIcon(MenuBarIcon.image(.transcribing), "tape: transcribing")
        } else {
            statusLine.title = "Ready"
            setIcon(MenuBarIcon.image(.ready), "tape: ready")
        }
    }

    /// 0:42, 12:04, 1:42:09 — seconds tick so a start is visibly alive.
    private static func elapsed(since start: Date) -> String {
        let s = max(0, Int(Date().timeIntervalSince(start)))
        return s >= 3600
            ? String(format: "%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60)
            : String(format: "%d:%02d", s / 60, s % 60)
    }

    private func setIcon(_ image: NSImage?, _ help: String) {
        statusItem.button?.image = image
        statusItem.button?.toolTip = help
    }

    @objc private func recordNow() {
        if let recording {
            // Same source: a split call stays tracked and still stops on hang-up.
            let source = recording.source
            finishRecording()
            startRecording(source: source)
        } else {
            detectionApp = nil
            startRecording(source: "manual")
        }
    }

    private func startRecording(source: String) {
        guard !startingRecording else { return }
        startingRecording = true
        render()
        // Wait for any queued config mutations on `engineQueue` to land on disk
        // and launch from the committed snapshot rather than optimistic UI state.
        engineQueue.async { [weak self] in
            let fresh = loadEngineConfig()
            DispatchQueue.main.async {
                guard let self else { return }
                self.startingRecording = false
                guard let fresh else {
                    self.engineMissing = true
                    slog("recording failed to start: could not load engine config")
                    self.render()
                    return
                }
                self.config = fresh
                self.configLoaded = true
                self.engineMissing = false
                self.launchRecording(source: source, profile: fresh.defaultProfile)
            }
        }
    }

    private func launchRecording(source: String, profile: String) {
        do {
            let p = try tapeProcess(["record", "--source", source,
                                     "--profile", profile])
            let out = Pipe()
            p.standardOutput = out
            p.standardError = shellLog
            let output = RecordOutput(out) { [weak self, weak p] line in
                guard line.hasPrefix("stopped:") else { return }
                DispatchQueue.main.async {
                    guard let self, let p else { return }
                    self.captureStopped(p)
                }
            }
            p.terminationHandler = { [weak self] proc in
                DispatchQueue.main.async { self?.recordEnded(proc) }
            }
            try p.run()
            recording = Recording(process: p, output: output, source: source,
                                  profile: profile, started: Date())
            coldPolls = 0
            slog("recording started (source \(source), profile \(profile))")
        } catch {
            slog("recording failed to start: \(error)")
        }
        updateElapsedTimer()
        render()
    }

    @objc private func stopRecording() {
        finishRecording()
        detectionApp = nil
        render()
    }

    /// SIGINT → tape record stops tapecap, transcribes, prints the path.
    /// The process lives on in `finishing` until it exits.
    private func finishRecording() {
        guard let recording else { return }
        recording.process.interrupt()
        moveToFinishing(recording)
    }

    private func moveToFinishing(_ recording: Recording) {
        finishing[ObjectIdentifier(recording.process)] = recording
        self.recording = nil
        updateElapsedTimer()
    }

    /// The engine ended the recording itself (the room went quiet) and is now
    /// transcribing: stop showing a recording, and let detection start one.
    private func captureStopped(_ proc: Process) {
        guard let recording, recording.process === proc else { return }
        slog("recording stopped itself (quiet room); transcribing")
        moveToFinishing(recording)
        detectionApp = nil
        coldPolls = 0
        render()
    }

    /// Ticks only while recording; in .common mode so the open menu updates too.
    private func updateElapsedTimer() {
        if recording == nil {
            elapsedTimer?.invalidate()
            elapsedTimer = nil
        } else if elapsedTimer == nil {
            let t = Timer(timeInterval: 1, repeats: true) { [weak self] _ in self?.render() }
            RunLoop.main.add(t, forMode: .common)
            elapsedTimer = t
        }
    }

    private func recordEnded(_ proc: Process) {
        let output: RecordOutput?
        if let recording, recording.process === proc {
            // Exited while still current: a failure before or during recording.
            output = recording.output
            self.recording = nil
            detectionApp = nil
            coldPolls = 0
            updateElapsedTimer()
        } else {
            output = finishing.removeValue(forKey: ObjectIdentifier(proc))?.output
        }
        let notePath = output?.finish()
            .last { !$0.isEmpty && !$0.hasPrefix("stopped:") }
        render()

        if let notePath, proc.terminationStatus == 0 {
            lastNotePath = notePath
            openLastNoteItem.isEnabled = true
            slog("note written: \(notePath)")
        } else {
            slog("recording exited (status \(proc.terminationStatus))")
            statusLine.title = "last recording failed — see ~/Library/Logs/tapebar.log"
        }
        // Expire old transcribed audio opportunistically after each meeting.
        if let cleanup = try? tapeProcess(["cleanup"]) {
            cleanup.standardOutput = shellLog
            cleanup.standardError = shellLog
            try? cleanup.run()
        }
    }

    private func detectTick() {
        // Auto-stop first: a recording we started must end even if auto-record
        // was switched off mid-meeting or the engine blipped. Tracked by app
        // (allowlist prefix), not the exact helper id — browsers can hand the
        // mic between helper processes during one call.
        if recording != nil, let app = detectionApp {
            let hot = MeetingDetector.micHotMeetingApps()
            if hot.contains(where: { MeetingDetector.app(for: $0) == app }) {
                coldPolls = 0
            } else {
                coldPolls += 1
                if coldPolls >= Self.stopAfterColdPolls {
                    slog("detect: \(app) mic cold — stopping")
                    stopRecording()
                }
            }
            return
        }
        guard autoRecord, configLoaded, !engineMissing else { return }
        guard recording == nil, !startingRecording else { return }
        let hot = MeetingDetector.micHotMeetingApps()

        candidates = candidates.filter { hot.contains($0.key) }
        for bundle in hot {
            let since = candidates[bundle] ?? Date()
            candidates[bundle] = since
            if Date().timeIntervalSince(since) >= Self.recordAfter {
                let source = MeetingDetector.source(for: bundle) ?? "meeting"
                slog("detect: auto-recording \(bundle) (\(source))")
                detectionApp = MeetingDetector.app(for: bundle)
                coldPolls = 0
                candidates.removeValue(forKey: bundle)
                startRecording(source: source)
                break
            }
        }
    }

    private func changeDefaultProfile(_ name: String) {
        pendingProfile = name
        rebuildProfileMenu()
        render()
        setConfig([("default_profile", name)])
    }

    @objc private func selectProfile(_ sender: NSMenuItem) {
        changeDefaultProfile(sender.title)
    }

    @objc private func openSettings() {
        settingsController.show(
            notesDir: config?.notesDir
                ?? FileManager.default.homeDirectoryForCurrentUser
                    .appendingPathComponent("Documents/tape").path,
            retentionDays: config?.retentionDays ?? 7,
            aec: config?.aec ?? false,
            offlineAec: config?.offlineAec ?? true,
            profiles: config?.profiles ?? [:],
            backends: config?.backends ?? [:],
            currentProfile: selectedProfile)
    }

    /// Run an engine command that changes config, then reload everything
    /// that renders it (menu, settings window). Serialized: several writes in
    /// a row must apply in order, never race (the engine also locks the file).
    private let engineQueue = DispatchQueue(label: "tape.tapebar.engine")

    private func setConfig(_ pairs: [(String, String)]) {
        let keysSummary = pairs.map { $0.0 }.joined(separator: ", ")
        let payload: Data
        do {
            payload = try configSetInput(pairs: pairs)
        } catch {
            slog("config set (\(keysSummary)): failed to encode payload: \(error)")
            return
        }
        runEngine(["config", "set", "--stdin"], stdin: payload, logLabel: "config set \(keysSummary)")
    }

    private func runEngine(_ arguments: [String], stdin: Data? = nil, logLabel: String? = nil) {
        let safeLabel = logLabel ?? redactEngineArguments(arguments)
        configGeneration += 1
        let gen = configGeneration
        engineQueue.async { [weak self] in
            do {
                let p = try tapeProcess(arguments)
                p.standardOutput = shellLog
                p.standardError = shellLog
                var inputPipe: Pipe?
                if stdin != nil {
                    let pipe = Pipe()
                    p.standardInput = pipe
                    inputPipe = pipe
                }
                try p.run()
                if let stdin, let inputPipe {
                    inputPipe.fileHandleForWriting.write(stdin)
                    try? inputPipe.fileHandleForWriting.close()
                }
                p.waitUntilExit()
                if p.terminationStatus != 0 { slog("\(safeLabel) failed") }
            } catch {
                slog("\(safeLabel): \(error)")
            }
            let loaded = loadEngineConfig()
            DispatchQueue.main.async {
                self?.applyLoadedConfig(loaded, generation: gen)
            }
        }
    }

    private func openConfigFile() {
        // The engine owns the file — it writes the template, we only open it.
        engineQueue.async {
            if let p = try? tapeProcess(["config", "init"]) {
                p.standardOutput = shellLog
                p.standardError = shellLog
                try? p.run()
                p.waitUntilExit()
            }
            DispatchQueue.main.async { NSWorkspace.shared.open(configPath) }
        }
    }

    @objc private func toggleAutoRecord(_ sender: NSMenuItem) {
        autoRecord.toggle()
        sender.state = autoRecord ? .on : .off
        candidates.removeAll()
    }

    @objc private func openLastNote() {
        guard let lastNotePath else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: lastNotePath))
    }

    @objc private func openNotesFolder() {
        let path = config?.notesDir
            ?? FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Documents/tape").path
        NSWorkspace.shared.open(URL(fileURLWithPath: path, isDirectory: true))
    }

    @objc private func toggleLoginItem(_ sender: NSMenuItem) {
        do {
            if SMAppService.mainApp.status == .enabled {
                try SMAppService.mainApp.unregister()
                sender.state = .off
            } else {
                try SMAppService.mainApp.register()  // needs the .app bundle
                sender.state = .on
            }
        } catch {
            slog("launch-at-login: \(error)")
        }
    }

    @objc private func quit() {
        // A recording in flight finishes on its own: tape record survives the
        // interrupt and writes the note (path lands in the shell log).
        recording?.process.interrupt()
        exit(0)
    }
}

public enum TapeBarApp {
    public static func run() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)  // menu bar only, no dock icon
        let delegate = AppDelegate()
        app.delegate = delegate
        app.run()
    }
}
