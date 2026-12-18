import AVFoundation
import CoreAudio
import Foundation

final class SystemTapCapture {
    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var aggregateID = AudioObjectID(kAudioObjectUnknown)
    private var ioProcID: AudioDeviceIOProcID?
    private var pipeline: AudioPipeline?
    private var format = AudioStreamBasicDescription()
    private let recordingStartNanos: UInt64
    private var sourceFrames: Int64 = 0
    private var started = false

    init(directory: URL, recordingStartNanos: UInt64) throws {
        self.recordingStartNanos = recordingStartNanos
        do {
            let ownProcess = try currentProcessAudioObject()
            // A process with no Core Audio clients maps to kAudioObjectUnknown. tapecap
            // never renders output, so an empty list is equivalent to excluding itself.
            let excludedProcesses = ownProcess == kAudioObjectUnknown ? [] : [ownProcess]
            let description = CATapDescription(monoGlobalTapButExcludeProcesses: excludedProcesses)
            description.name = "tapecap system mix"
            description.uuid = UUID()
            description.isPrivate = true
            try check(AudioHardwareCreateProcessTap(description, &tapID), "create system audio process tap")

            do {
                format = try audioObjectValue(tapID, selector: kAudioTapPropertyFormat)
            } catch {
                throw CaptureError.message("system audio capture unavailable; grant System Audio Recording Only permission in System Settings > Privacy & Security (\(error))")
            }
            guard format.mSampleRate > 0, format.mChannelsPerFrame > 0 else {
                throw CaptureError.message("system audio tap returned an unusable format")
            }
            guard format.mFormatID == kAudioFormatLinearPCM,
                  format.mBitsPerChannel == 32,
                  (format.mFormatFlags & kAudioFormatFlagIsFloat) != 0 else {
                throw CaptureError.message("system audio tap returned unsupported non-Float32 PCM")
            }
            pipeline = try AudioPipeline(channel: "them", sourceSampleRate: format.mSampleRate,
                                         directory: directory)

            let aggregateUID = "com.tape.tapecap.\(UUID().uuidString)"
            let tapEntry: [String: Any] = [
                kAudioSubTapUIDKey: description.uuid.uuidString,
                kAudioSubTapDriftCompensationKey: true,
            ]
            let aggregate: [String: Any] = [
                kAudioAggregateDeviceNameKey: "tapecap private aggregate",
                kAudioAggregateDeviceUIDKey: aggregateUID,
                kAudioAggregateDeviceIsPrivateKey: true,
                kAudioAggregateDeviceTapListKey: [tapEntry],
            ]
            try check(AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &aggregateID),
                      "create private aggregate device")

            try check(AudioDeviceCreateIOProcIDWithBlock(&ioProcID, aggregateID, nil) { [weak self] _, inputData, _, _, _ in
                self?.receive(inputData)
            }, "install system audio IOProc")
        } catch {
            teardownHardware()
            pipeline?.finish()
            throw error
        }
    }

    func start() throws {
        guard let ioProcID else { throw CaptureError.message("system audio IOProc is unavailable") }
        let now = DispatchTime.now().uptimeNanoseconds
        let elapsed = now >= recordingStartNanos ? now - recordingStartNanos : 0
        sourceFrames = Int64(Double(elapsed) / 1_000_000_000 * format.mSampleRate)
        try check(AudioDeviceStart(aggregateID, ioProcID), "start system audio capture")
        started = true
    }

    func stop() {
        teardownHardware()
        pipeline?.finish()
        pipeline = nil
    }

    private func teardownHardware() {
        if started, let ioProcID { _ = AudioDeviceStop(aggregateID, ioProcID); started = false }
        if let ioProcID { _ = AudioDeviceDestroyIOProcID(aggregateID, ioProcID); self.ioProcID = nil }
        if aggregateID != kAudioObjectUnknown {
            _ = AudioHardwareDestroyAggregateDevice(aggregateID); aggregateID = kAudioObjectUnknown
        }
        if tapID != kAudioObjectUnknown { _ = AudioHardwareDestroyProcessTap(tapID); tapID = kAudioObjectUnknown }
    }

    private func receive(_ inputData: UnsafePointer<AudioBufferList>) {
        guard let pipeline else { return }
        let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inputData))
        guard !buffers.isEmpty else { return }
        let bytesPerSample = Int(format.mBitsPerChannel / 8)
        guard bytesPerSample == 4 else { return }
        let nonInterleaved = (format.mFormatFlags & kAudioFormatFlagIsNonInterleaved) != 0
        let channels = Int(format.mChannelsPerFrame)
        let frames = nonInterleaved
            ? Int(buffers[0].mDataByteSize) / bytesPerSample
            : Int(buffers[0].mDataByteSize) / (bytesPerSample * channels)
        let offset = sourceFrames
        let wrote = pipeline.ring.write(frames: frames, offsetFrames: offset) { destination, sourceOffset in
            let count = min(AudioRingBuffer.framesPerSlot, frames - sourceOffset)
            if nonInterleaved {
                for frame in 0..<count {
                    var value: Float = 0
                    for channel in 0..<min(channels, buffers.count) {
                        guard let data = buffers[channel].mData else { continue }
                        value += data.assumingMemoryBound(to: Float.self)[sourceOffset + frame]
                    }
                    destination[frame] = value / Float(channels)
                }
            } else {
                guard let data = buffers[0].mData else {
                    for frame in 0..<count { destination[frame] = 0 }
                    return
                }
                let source = data.assumingMemoryBound(to: Float.self)
                for frame in 0..<count {
                    var value: Float = 0
                    for channel in 0..<channels { value += source[(sourceOffset + frame) * channels + channel] }
                    destination[frame] = value / Float(channels)
                }
            }
        }
        sourceFrames += Int64(frames)
        pipeline.signal(wrote: wrote)
    }
}
