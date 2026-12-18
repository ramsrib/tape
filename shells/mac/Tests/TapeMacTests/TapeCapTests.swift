import Foundation
import XCTest
@testable import TapeCapCore

final class TapeCapTests: XCTestCase {
    func testArgumentsParseValidCombinations() throws {
        let dir = URL(fileURLWithPath: "/tmp/meeting", isDirectory: true)
        XCTAssertEqual(
            try CaptureArguments.parse(["--out", "/tmp/meeting"]),
            .run(CaptureArguments(output: dir, mode: .both, echoCancellation: false))
        )
        XCTAssertEqual(
            try CaptureArguments.parse(["--out", "/tmp/meeting", "--mic-only", "--aec"]),
            .run(CaptureArguments(output: dir, mode: .micOnly, echoCancellation: true))
        )
        XCTAssertEqual(
            try CaptureArguments.parse(["--sys-only", "--out", "/tmp/meeting", "--aec", "--no-aec"]),
            .run(CaptureArguments(output: dir, mode: .systemOnly, echoCancellation: false))
        )
        XCTAssertEqual(try CaptureArguments.parse(["--help"]), .help)
        XCTAssertEqual(try CaptureArguments.parse(["-h"]), .help)
    }

    func testArgumentsParseRejectsInvalidInput() {
        XCTAssertThrowsError(try CaptureArguments.parse([]))
        XCTAssertThrowsError(try CaptureArguments.parse(["--out"]))
        XCTAssertThrowsError(try CaptureArguments.parse(["--out", "--aec"]))
        XCTAssertThrowsError(try CaptureArguments.parse(["--out", "/a", "--out", "/b"]))
        XCTAssertThrowsError(try CaptureArguments.parse(["--out", "/a", "--mic-only", "--sys-only"]))
        XCTAssertThrowsError(try CaptureArguments.parse(["--out", "/a", "--bogus"]))
    }

    func testRingBufferRoundTripMultiSlotAndFull() {
        let ring = AudioRingBuffer(slotCount: 4)  // usable slots = 3
        let count = AudioRingBuffer.framesPerSlot + 100
        let wrote = ring.write(frames: count, offsetFrames: 1_000) { dst, srcOffset in
            let n = min(AudioRingBuffer.framesPerSlot, count - srcOffset)
            for i in 0..<n { dst[i] = Float(srcOffset + i) }
        }
        XCTAssertTrue(wrote)

        var seen: [(Int, Int64, Float)] = []
        while ring.read({ ptr, frames, offset in
            seen.append((frames, offset, ptr[0]))
        }) {}
        XCTAssertEqual(seen.count, 2)
        XCTAssertEqual(seen[0].0, AudioRingBuffer.framesPerSlot)
        XCTAssertEqual(seen[0].1, 1_000)
        XCTAssertEqual(seen[0].2, 0)
        XCTAssertEqual(seen[1].0, 100)
        XCTAssertEqual(seen[1].1, 1_000 + Int64(AudioRingBuffer.framesPerSlot))
        XCTAssertEqual(seen[1].2, Float(AudioRingBuffer.framesPerSlot))

        // Fill all 3 usable slots; 4th write must report overflow (false).
        for i in 0..<3 {
            XCTAssertTrue(ring.write(frames: 10, offsetFrames: Int64(i * 10)) { dst, _ in
                for j in 0..<10 { dst[j] = 1.0 }
            })
        }
        XCTAssertFalse(ring.write(frames: 10, offsetFrames: 30) { _, _ in })
    }

    func testWavWriterEmitsValidPcm16Header() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let url = dir.appendingPathComponent("test.wav")
        let samples: [Int16] = [0, 1000, -1000, Int16.max]
        try WavWriter.write(samples: samples, to: url, sampleRate: 16_000)

        let data = try Data(contentsOf: url)
        XCTAssertEqual(data.count, 44 + samples.count * 2)
        XCTAssertEqual(String(data: data[0..<4], encoding: .ascii), "RIFF")
        XCTAssertEqual(String(data: data[8..<12], encoding: .ascii), "WAVE")
        XCTAssertEqual(String(data: data[36..<40], encoding: .ascii), "data")
    }

    func testSegmenterSpeakingMarkerFlushAndClockResync() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let seg = Segmenter(channel: "me", directory: dir)
        let silence = [Int16](repeating: 0, count: 16_000)
        let speech = [Int16](repeating: 4_000, count: 16_000)  // RMS well above 0.012

        // Pure silence produces neither marker nor wav.
        seg.consume(silence, initialOffsetFrames: 0)
        XCTAssertFalse(FileManager.default.fileExists(atPath: dir.appendingPathComponent("speaking").path))
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: dir.path), [])

        // Speech creates the speaking marker while buffering.
        seg.consume(speech, initialOffsetFrames: 16_000)
        XCTAssertTrue(FileManager.default.fileExists(atPath: dir.appendingPathComponent("speaking").path))

        // 1 s of silence (> 700 ms threshold) flushes the wav and removes the marker.
        seg.consume(silence, initialOffsetFrames: 32_000)
        XCTAssertFalse(FileManager.default.fileExists(atPath: dir.appendingPathComponent("speaking").path))
        let wavsAfterFirst = try FileManager.default.contentsOfDirectory(atPath: dir.path).sorted()
        XCTAssertEqual(wavsAfterFirst.count, 1)
        // Pre-roll is 3200 frames (200 ms) before 16000 (1000 ms) → 800 ms
        XCTAssertEqual(wavsAfterFirst[0], "00000800.wav")

        // A clock gap > 100 ms resyncs offsets for the next utterance.
        seg.consume(speech, initialOffsetFrames: 160_000)  // 10.0 s on meeting clock
        seg.finish()
        let wavsAfterResync = try FileManager.default.contentsOfDirectory(atPath: dir.path).sorted()
        XCTAssertEqual(wavsAfterResync, ["00000800.wav", "00010000.wav"])
    }

    func testCaptureManifestExactKeysAndSnakeCase() throws {
        let start = Date(timeIntervalSince1970: 1_755_900_000)
        let end = start.addingTimeInterval(60)
        let data = try CaptureSession.makeManifestData(
            startedAt: start,
            endedAt: end,
            micDevice: "MacBook Pro Microphone",
            aecActive: false,
            channels: ["me", "them"]
        )
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(
            Set(object.keys),
            ["started", "ended", "mic_device", "aec", "channels", "sample_rate"]
        )
        XCTAssertEqual(object["mic_device"] as? String, "MacBook Pro Microphone")
        XCTAssertEqual(object["aec"] as? Bool, false)
        XCTAssertEqual(object["channels"] as? [String], ["me", "them"])
        XCTAssertEqual(object["sample_rate"] as? Int, 16_000)
    }
}
