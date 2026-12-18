import AVFoundation
import Foundation

public final class CaptureSession {
    public enum Mode: Equatable { case both, micOnly, systemOnly }

    private let output: URL
    private let mode: Mode
    private let echoCancellation: Bool
    private let stateQueue = DispatchQueue(label: "tape.tapecap.state")
    private var mic: MicCapture?
    private var system: SystemTapCapture?
    private var startedAt: Date?
    private var channels: [String] = []
    private var micDevice: String?
    private var aecActive = false
    private var stopping = false

    public init(output: URL, mode: Mode, echoCancellation: Bool = false) {
        self.output = output
        self.mode = mode
        self.echoCancellation = echoCancellation
    }

    public func start() throws {
        try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
        let needsMic = mode != .systemOnly
        let needsSystem = mode != .micOnly
        if needsMic {
            try requireMicrophonePermission()
            try FileManager.default.createDirectory(at: output.appendingPathComponent("me"), withIntermediateDirectories: true)
        }
        if needsSystem {
            try FileManager.default.createDirectory(at: output.appendingPathComponent("them"), withIntermediateDirectories: true)
        }

        let startNanos = DispatchTime.now().uptimeNanoseconds
        startedAt = Date()
        do {
            if needsMic {
                // AEC only when the speakers matter (a call being captured);
                // room recordings keep the raw mic.
                let capture = try MicCapture(directory: output.appendingPathComponent("me"),
                                             recordingStartNanos: startNanos,
                                             echoCancellation: needsSystem && echoCancellation)
                mic = capture
                try capture.start()
                channels.append("me")
                aecActive = capture.echoCancellationActive
                micDevice = defaultInputDeviceName()  // at start: teardown state made stop-time lookups flaky
            }
            if needsSystem {
                let capture = try SystemTapCapture(directory: output.appendingPathComponent("them"), recordingStartNanos: startNanos)
                system = capture
                try capture.start()
                channels.append("them")
            }
        } catch {
            system?.stop(); system = nil
            mic?.stop(); mic = nil
            throw error
        }
        FileHandle.standardError.write(Data("recording started: \(channels.joined(separator: ",")) -> \(output.path)\n".utf8))
    }

    public func stop(completion: @escaping (Result<Void, Error>) -> Void) {
        stateQueue.async { [self] in
            guard !stopping else { return }
            stopping = true
            system?.stop(); system = nil
            if let capture = mic {
                capture.stop()
                aecActive = capture.echoCancellationActive
            }
            mic = nil
            do {
                try writeManifest()
                completion(.success(()))
            } catch {
                completion(.failure(error))
            }
        }
    }

    private func requireMicrophonePermission() throws {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: return
        case .denied, .restricted:
            throw CaptureError.message("microphone permission denied; enable it in System Settings > Privacy & Security > Microphone")
        case .notDetermined:
            let semaphore = DispatchSemaphore(value: 0)
            var granted = false
            AVCaptureDevice.requestAccess(for: .audio) { value in granted = value; semaphore.signal() }
            semaphore.wait()
            if !granted {
                throw CaptureError.message("microphone permission denied; enable it in System Settings > Privacy & Security > Microphone")
            }
        @unknown default:
            throw CaptureError.message("unknown microphone authorization state")
        }
    }

    static func makeManifestData(startedAt: Date, endedAt: Date, micDevice: String?,
                                 aecActive: Bool, channels: [String],
                                 sampleRate: Int = 16_000) throws -> Data {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let object: [String: Any] = [
            "started": formatter.string(from: startedAt),
            "ended": formatter.string(from: endedAt),
            "mic_device": micDevice ?? NSNull(),
            "aec": aecActive,
            "channels": channels,
            "sample_rate": sampleRate,
        ]
        return try JSONSerialization.data(withJSONObject: object, options: [.prettyPrinted, .sortedKeys])
    }

    private func writeManifest() throws {
        guard let startedAt else { return }
        let data = try Self.makeManifestData(startedAt: startedAt, endedAt: Date(),
                                             micDevice: micDevice, aecActive: aecActive,
                                             channels: channels)
        try data.write(to: output.appendingPathComponent("capture.json"), options: .atomic)
    }
}
