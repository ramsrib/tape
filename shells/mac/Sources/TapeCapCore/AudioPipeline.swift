import AVFoundation
import Foundation
import Synchronization

final class AudioPipeline {
    let ring = AudioRingBuffer()
    private let sourceFormat: AVAudioFormat
    private let targetFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16_000, channels: 1, interleaved: false)!
    private let converter: AVAudioConverter
    private let segmenter: Segmenter
    private let queue: DispatchQueue
    private let semaphore = DispatchSemaphore(value: 0)
    private let running = Atomic<Bool>(true)
    private let dropped = Atomic<Bool>(false)

    init(channel: String, sourceSampleRate: Double, directory: URL) throws {
        guard let source = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: sourceSampleRate, channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: source, to: targetFormat) else {
            throw CaptureError.message("cannot create \(channel) audio converter")
        }
        sourceFormat = source
        self.converter = converter
        segmenter = Segmenter(channel: channel, directory: directory)
        queue = DispatchQueue(label: "tape.tapecap.\(channel)", qos: .userInitiated)
        queue.async { [self] in worker() }
    }

    func signal(wrote: Bool) {
        if !wrote { dropped.store(true, ordering: .relaxed) }
        semaphore.signal()
    }

    func finish() {
        running.store(false, ordering: .releasing)
        semaphore.signal()
        queue.sync {}
        if dropped.load(ordering: .relaxed) {
            FileHandle.standardError.write(Data("tapecap: warning: audio was dropped because a capture worker fell behind\n".utf8))
        }
    }

    private func worker() {
        while running.load(ordering: .acquiring) || drainOne() {
            if !drainOne() { semaphore.wait() }
        }
        while drainOne() {}
        segmenter.finish()
    }

    private func drainOne() -> Bool {
        ring.read { pointer, count, sourceOffset in
            guard let input = AVAudioPCMBuffer(pcmFormat: sourceFormat, frameCapacity: AVAudioFrameCount(count)) else { return }
            input.frameLength = AVAudioFrameCount(count)
            input.floatChannelData![0].update(from: pointer, count: count)
            let capacity = AVAudioFrameCount(ceil(Double(count) * 16_000 / sourceFormat.sampleRate) + 32)
            guard let output = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: capacity) else { return }
            var supplied = false
            var conversionError: NSError?
            converter.convert(to: output, error: &conversionError) { _, status in
                if supplied { status.pointee = .noDataNow; return nil }
                supplied = true
                status.pointee = .haveData
                return input
            }
            if let conversionError {
                FileHandle.standardError.write(Data("tapecap: audio conversion failed: \(conversionError)\n".utf8))
                return
            }
            let values = UnsafeBufferPointer(start: output.floatChannelData![0], count: Int(output.frameLength))
            let pcm = values.map { value -> Int16 in
                Int16(clamping: Int((max(-1, min(1, value)) * Float(Int16.max)).rounded()))
            }
            let targetOffset = Int64(Double(sourceOffset) * 16_000 / sourceFormat.sampleRate)
            segmenter.consume(pcm, initialOffsetFrames: targetOffset)
        }
    }
}
