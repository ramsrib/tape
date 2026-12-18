import Foundation
import Synchronization

/// Fixed storage keeps allocation and locking out of Core Audio callbacks.
/// Single producer (render thread), single consumer (pipeline worker).
final class AudioRingBuffer {
    static let framesPerSlot = 4_096
    private let slotCount: Int
    private let samples: UnsafeMutablePointer<Float>
    private let frameCounts: UnsafeMutablePointer<Int>
    private let offsets: UnsafeMutablePointer<Int64>
    // Acquire/release pairs publish slot contents across threads: without
    // them ARM64 may make an index store visible before the slot's audio
    // writes, handing the other side garbage frames. (The pipeline's
    // semaphore only orders the wait path, not busy drains.)
    private let writeIndex = Atomic<Int>(0)
    private let readIndex = Atomic<Int>(0)

    init(slotCount: Int = 128) {
        self.slotCount = slotCount
        samples = .allocate(capacity: slotCount * Self.framesPerSlot)
        samples.initialize(repeating: 0, count: slotCount * Self.framesPerSlot)
        frameCounts = .allocate(capacity: slotCount)
        frameCounts.initialize(repeating: 0, count: slotCount)
        offsets = .allocate(capacity: slotCount)
        offsets.initialize(repeating: 0, count: slotCount)
    }

    deinit {
        samples.deallocate()
        frameCounts.deallocate()
        offsets.deallocate()
    }

    /// One producer only. Returns false when the worker has fallen behind.
    func write(frames: Int, offsetFrames: Int64, fill: (UnsafeMutablePointer<Float>, Int) -> Void) -> Bool {
        var slot = writeIndex.load(ordering: .relaxed)  // producer owns it
        var sourceOffset = 0
        while sourceOffset < frames {
            let next = (slot + 1) % slotCount
            if next == readIndex.load(ordering: .acquiring) { return false }
            let count = min(Self.framesPerSlot, frames - sourceOffset)
            fill(samples.advanced(by: slot * Self.framesPerSlot), sourceOffset)
            frameCounts[slot] = count
            offsets[slot] = offsetFrames + Int64(sourceOffset)
            writeIndex.store(next, ordering: .releasing)
            slot = next
            sourceOffset += count
        }
        return true
    }

    /// One consumer only. The pointer remains valid for the duration of body.
    func read(_ body: (UnsafePointer<Float>, Int, Int64) -> Void) -> Bool {
        let slot = readIndex.load(ordering: .relaxed)  // consumer owns it
        guard slot != writeIndex.load(ordering: .acquiring) else { return false }
        body(UnsafePointer(samples.advanced(by: slot * Self.framesPerSlot)), frameCounts[slot], offsets[slot])
        readIndex.store((slot + 1) % slotCount, ordering: .releasing)
        return true
    }
}
