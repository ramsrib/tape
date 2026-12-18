import CoreAudio
import Foundation

/// Meeting detection: which meeting apps currently hold a running Core Audio
/// *input* stream (mic hot). Same process-object API family the capture tap
/// uses, so a meeting app is visible here the moment it joins a call — no
/// screen scraping, no calendar required.
///
/// Matching is by bundle-id PREFIX, not equality: the process that actually
/// holds the mic is usually a helper — Chrome's audio lives in
/// com.google.Chrome.helper, Safari's in com.apple.WebKit.GPU, Electron apps
/// in <id>.helper. Exact matching silently missed every browser meeting
/// (Google Meet, 2026-08-24).

let meetingApps: [String: String] = [
    "us.zoom.xos": "zoom",
    "com.microsoft.teams2": "teams",
    "com.microsoft.teams": "teams",
    "com.tinyspeck.slackmacgap": "slack",
    "com.hnc.Discord": "discord",
    "Cisco-Systems.Spark": "webex",
    "com.apple.FaceTime": "facetime",
    "com.google.Chrome": "browser",   // covers .helper and PWA .app.* ids
    "com.apple.Safari": "browser",
    "com.apple.WebKit": "browser",    // Safari's out-of-process media stack
    "company.thebrowser.Browser": "browser",
    "com.brave.Browser": "browser",
    "org.mozilla.firefox": "browser",
    "com.microsoft.edgemac": "browser",
    "com.vivaldi.Vivaldi": "browser",
]

enum MeetingDetector {
    /// Bundles logged once per run so a missed meeting app is diagnosable
    /// from ~/Library/Logs/tapebar.log instead of invisible.
    private static var loggedUnknown: Set<String> = []

    /// The allowlist prefix a bundle id matched — identifies the *app*
    /// across its helper processes.
    static func app(for bundle: String) -> String? {
        meetingApps.keys.first { bundle == $0 || bundle.hasPrefix($0 + ".") }
    }

    static func source(for bundle: String) -> String? {
        app(for: bundle).flatMap { meetingApps[$0] }
    }

    /// Bundle ids of allowlisted apps with a live input stream right now.
    static func micHotMeetingApps() -> Set<String> {
        var hot: Set<String> = []
        for object in processObjects() {
            guard isRunningInput(object), let bundle = bundleID(object) else { continue }
            if source(for: bundle) != nil {
                hot.insert(bundle)
            } else if loggedUnknown.count < 200, loggedUnknown.insert(bundle).inserted {
                slog("detect: mic hot but not a known meeting app: \(bundle)")
            }
        }
        return hot
    }

    private static func processObjects() -> [AudioObjectID] {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyProcessObjectList,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        let system = AudioObjectID(kAudioObjectSystemObject)
        guard AudioObjectGetPropertyDataSize(system, &address, 0, nil, &size) == noErr,
              size > 0 else { return [] }
        var list = [AudioObjectID](repeating: 0,
                                   count: Int(size) / MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(system, &address, 0, nil, &size, &list) == noErr
        else { return [] }
        return list
    }

    private static func bundleID(_ object: AudioObjectID) -> String? {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioProcessPropertyBundleID,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
        var value: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(object, &address, 0, nil, &size, &value) == noErr,
              let value else { return nil }
        let string = value.takeRetainedValue() as String
        return string.isEmpty ? nil : string
    }

    private static func isRunningInput(_ object: AudioObjectID) -> Bool {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioProcessPropertyIsRunningInput,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
        var running: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        return AudioObjectGetPropertyData(object, &address, 0, nil, &size, &running) == noErr
            && running != 0
    }
}
