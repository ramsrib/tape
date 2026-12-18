import AVFoundation
import Foundation

/// Microphone capture. One engine for the session (abra rule #1), but the
/// engine is *rebuilt* when the audio device configuration changes — a
/// fixed-format tap goes silent otherwise (AirPods connect, another process
/// releases voice processing…). Seen live 2026-08-28: the mic channel died
/// 3 s into a meeting.
/// One engine + pipeline + frame counter, immutable as a unit. The render
/// callback captures *its* generation, never `self`'s mutable state, so a
/// rebuild on another thread can't hand it a half-torn-down pipeline or
/// reset its clock underneath it.
private final class MicGeneration {
    let engine: AVAudioEngine
    let pipeline: AudioPipeline
    let sampleRate: Double
    var sourceFrames: Int64 = 0  // touched only by this generation's render thread

    init(engine: AVAudioEngine, pipeline: AudioPipeline, sampleRate: Double) {
        self.engine = engine
        self.pipeline = pipeline
        self.sampleRate = sampleRate
    }
}

final class MicCapture {
    private var generation: MicGeneration
    private let directory: URL
    private let recordingStartNanos: UInt64
    private let echoCancellation: Bool
    private let queue = DispatchQueue(label: "tape.tapecap.mic")
    private var started = false
    private var rebuilding = false
    private var generationIsRetired = false
    private var observer: NSObjectProtocol?
    private(set) var echoCancellationActive = false

    init(directory: URL, recordingStartNanos: UInt64, echoCancellation: Bool) throws {
        self.directory = directory
        self.recordingStartNanos = recordingStartNanos
        self.echoCancellation = echoCancellation
        generation = try Self.makeGeneration(directory: directory, recordingStartNanos: recordingStartNanos,
                                             echoCancellation: echoCancellation, active: &echoCancellationActive)
    }

    private static func makeGeneration(directory: URL, recordingStartNanos: UInt64,
                                       echoCancellation: Bool, active: inout Bool) throws -> MicGeneration {
        let engine = AVAudioEngine()
        let format = try prepare(engine, echoCancellation: echoCancellation, active: &active)
        let pipeline = try AudioPipeline(channel: "me", sourceSampleRate: format.sampleRate,
                                         directory: directory)
        let generation = MicGeneration(engine: engine, pipeline: pipeline, sampleRate: format.sampleRate)
        installTap(on: generation)
        return generation
    }

    /// Enable voice processing (if wanted) and return the input format —
    /// queried only afterwards, because voice processing changes it.
    private static func prepare(_ engine: AVAudioEngine, echoCancellation: Bool,
                                active: inout Bool) throws -> AVAudioFormat {
        let input = engine.inputNode
        active = false
        if echoCancellation {
            do {
                try input.setVoiceProcessingEnabled(true)
                // Voice processing ducks all other audio by default (phone-call
                // behaviour) — the user's meeting went quiet while recording
                // (2026-08-25). We only want the echo canceller.
                input.voiceProcessingOtherAudioDuckingConfiguration =
                    AVAudioVoiceProcessingOtherAudioDuckingConfiguration(
                        enableAdvancedDucking: false, duckingLevel: .min)
                active = true
            } catch {
                FileHandle.standardError.write(
                    Data("tapecap: echo cancellation unavailable: \(error)\n".utf8))
            }
        }
        let format = input.inputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            throw CaptureError.message("microphone has no usable input format")
        }
        return format
    }

    private static func installTap(on generation: MicGeneration) {
        let format = generation.engine.inputNode.inputFormat(forBus: 0)
        // Capture the generation, not `self`: everything the callback touches
        // belongs to this engine's lifetime.
        generation.engine.inputNode.installTap(onBus: 0, bufferSize: 2_048, format: format) { buffer, _ in
            guard let channels = buffer.floatChannelData else { return }
            let frames = Int(buffer.frameLength)
            let channelCount = Int(buffer.format.channelCount)
            let offset = generation.sourceFrames
            let wrote = generation.pipeline.ring.write(frames: frames, offsetFrames: offset) { destination, sourceOffset in
                let count = min(AudioRingBuffer.framesPerSlot, frames - sourceOffset)
                for frame in 0..<count {
                    var value: Float = 0
                    for channel in 0..<channelCount { value += channels[channel][sourceOffset + frame] }
                    destination[frame] = value / Float(channelCount)
                }
            }
            generation.sourceFrames += Int64(frames)
            generation.pipeline.signal(wrote: wrote)
        }
    }

    /// Frame position on the meeting clock, so segments after a rebuild keep
    /// wall-clock offsets. Called before the engine starts, so no render
    /// callback is touching the counter.
    private func anchor(_ generation: MicGeneration) {
        let now = DispatchTime.now().uptimeNanoseconds
        let elapsed = now >= recordingStartNanos ? now - recordingStartNanos : 0
        generation.sourceFrames = Int64(Double(elapsed) / 1_000_000_000 * generation.sampleRate)
    }

    func start() throws {
        try queue.sync {
            anchor(generation)
            observer = NotificationCenter.default.addObserver(
                forName: .AVAudioEngineConfigurationChange, object: nil, queue: nil) { [weak self] note in
                guard let self, let changed = note.object as? AVAudioEngine else { return }
                self.queue.async {
                    // Only the current generation's engine matters; a stale
                    // notification for an engine we already retired is noise.
                    guard self.started, !self.rebuilding,
                          changed === self.generation.engine else { return }
                    self.beginRebuild()
                }
            }
            generation.engine.prepare()
            do { try generation.engine.start(); started = true }
            catch { throw CaptureError.message("microphone capture failed to start: \(error)") }
        }
    }

    /// Retire a generation: stopping the engine blocks until its render
    /// thread is quiescent, so no callback is in flight when the pipeline is
    /// flushed.
    private func retire(_ generation: MicGeneration) {
        generation.engine.stop()
        generation.engine.inputNode.removeTap(onBus: 0)
        generation.pipeline.finish()
    }

    /// Device configuration changed: build a fresh engine on the new format.
    /// The old pipeline's segments are complete; the new one continues on the
    /// same meeting clock. Runs on `queue`.
    private func beginRebuild() {
        guard started, !rebuilding else { return }
        rebuilding = true
        FileHandle.standardError.write(Data(
            "tapecap: audio device configuration changed — rebuilding mic capture\n".utf8))
        retire(generation)
        generationIsRetired = true
        rebuild(attempt: 1)
    }

    private func rebuild(attempt: Int) {
        guard started, rebuilding else { return }
        var fresh: MicGeneration?
        var freshAECActive = false
        do {
            let built = try Self.makeGeneration(directory: directory,
                                                recordingStartNanos: recordingStartNanos,
                                                echoCancellation: echoCancellation,
                                                active: &freshAECActive)
            fresh = built
            anchor(built)
            built.engine.prepare()
            try built.engine.start()
            generation = built
            generationIsRetired = false
            echoCancellationActive = freshAECActive
            rebuilding = false
            FileHandle.standardError.write(Data(
                "tapecap: mic capture rebuilt (\(Int(built.sampleRate)) Hz) after \(attempt) attempts\n".utf8))
        } catch {
            if let fresh { retire(fresh) }
            let delay = min(8.0, 0.5 * pow(2.0, Double(min(attempt - 1, 4))))
            FileHandle.standardError.write(Data(
                "tapecap: ERROR: mic capture rebuild attempt \(attempt) failed: \(error); retrying in \(delay)s\n".utf8))
            queue.asyncAfter(deadline: .now() + delay) { [weak self] in
                guard let self, self.started, self.rebuilding else { return }
                self.rebuild(attempt: attempt + 1)
            }
        }
    }

    func stop() {
        if let observer { NotificationCenter.default.removeObserver(observer) }
        queue.sync {
            started = false
            rebuilding = false
            if !generationIsRetired {
                retire(generation)
                generationIsRetired = true
            }
        }
    }
}
