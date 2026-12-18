import Foundation

final class Segmenter {
    private let channel: String
    private let directory: URL
    private let sampleRate = 16_000
    private let preRollFrames = 3_200
    private let silenceFrames = 11_200
    private let maxFrames = 480_000
    private let speechThreshold: Float = 0.012
    private var preRoll: [Int16] = []
    private var segment: [Int16] = []
    private var segmentStartFrame: Int64 = 0
    private var totalFrames: Int64 = 0
    private var silenceCount = 0
    private var hasSpeech = false
    private var receivedAudio = false

    init(channel: String, directory: URL) {
        self.channel = channel
        self.directory = directory
        preRoll.reserveCapacity(preRollFrames)
        segment.reserveCapacity(maxFrames)
    }

    // Converter rounding jitters the reported offset by a few frames; a
    // divergence beyond this means audio was actually lost (ring drop) and
    // the clock must resync or every later segment lands early.
    private let resyncToleranceFrames: Int64 = 1_600  // 100 ms

    func consume(_ samples: [Int16], initialOffsetFrames: Int64) {
        if !receivedAudio {
            totalFrames = initialOffsetFrames
            receivedAudio = true
        } else if abs(initialOffsetFrames - totalFrames) > resyncToleranceFrames {
            let gap = Double(initialOffsetFrames - totalFrames) / 16_000
            FileHandle.standardError.write(
                Data("tapecap: \(channel) clock resync (gap of \(gap)s)\n".utf8))
            flush()  // the open segment ended at the gap
            preRoll.removeAll(keepingCapacity: true)
            totalFrames = initialOffsetFrames
        }
        let analysisFrames = 320
        var index = 0
        while index < samples.count {
            let end = min(index + analysisFrames, samples.count)
            let block = samples[index..<end]
            var energy: Double = 0
            for value in block {
                let normalized = Double(value) / Double(Int16.max)
                energy += normalized * normalized
            }
            let rms = Float(sqrt(energy / Double(max(block.count, 1))))
            process(block, speech: rms >= speechThreshold)
            index = end
        }
    }

    private func process(_ block: ArraySlice<Int16>, speech: Bool) {
        if segment.isEmpty {
            if speech {
                segmentStartFrame = max(0, totalFrames - Int64(preRoll.count))
                segment.append(contentsOf: preRoll)
                segment.append(contentsOf: block)
                hasSpeech = true
                silenceCount = 0
                preRoll.removeAll(keepingCapacity: true)
                markSpeaking()
            } else {
                preRoll.append(contentsOf: block)
                if preRoll.count > preRollFrames { preRoll.removeFirst(preRoll.count - preRollFrames) }
            }
        } else {
            segment.append(contentsOf: block)
            if speech {
                hasSpeech = true
                silenceCount = 0
            } else {
                silenceCount += block.count
            }
            if silenceCount >= silenceFrames || segment.count >= maxFrames { flush() }
        }
        totalFrames += Int64(block.count)
    }

    func finish() { flush() }

    /// `<channel>/speaking` exists (holding the open segment's start, ms)
    /// while speech is buffered: up to 30 s of talk is otherwise invisible in
    /// the spool, and `tape record`'s quiet stop must not end a recording
    /// mid-sentence.
    /// Removed after the segment's wav lands, so the two overlap, never gap.
    private var speakingMarker: URL { directory.appendingPathComponent("speaking") }

    private func markSpeaking() {
        let offsetMS = segmentStartFrame * 1_000 / Int64(sampleRate)
        try? Data("\(offsetMS)\n".utf8).write(to: speakingMarker, options: .atomic)
    }

    private func flush() {
        guard !segment.isEmpty else { return }
        defer {
            segment.removeAll(keepingCapacity: true)
            hasSpeech = false
            silenceCount = 0
            try? FileManager.default.removeItem(at: speakingMarker)
        }
        guard hasSpeech else { return }
        let offsetMS = segmentStartFrame * 1_000 / Int64(sampleRate)
        let name = String(format: "%08lld.wav", offsetMS)
        let url = directory.appendingPathComponent(name)
        do {
            try WavWriter.write(samples: segment, to: url)
            let duration = Double(segment.count) / Double(sampleRate)
            FileHandle.standardError.write(Data("segment \(url.path) \(String(format: "%.3f", duration))s\n".utf8))
        } catch {
            FileHandle.standardError.write(Data("tapecap: failed to write \(url.path): \(error)\n".utf8))
        }
    }
}
