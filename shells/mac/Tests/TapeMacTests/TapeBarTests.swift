import Foundation
import XCTest
@testable import TapeBarCore

final class TapeBarTests: XCTestCase {
    func testMeetingDetectorPrefixMatching() {
        XCTAssertEqual(MeetingDetector.app(for: "us.zoom.xos"), "us.zoom.xos")
        XCTAssertEqual(MeetingDetector.source(for: "us.zoom.xos"), "zoom")
        XCTAssertEqual(MeetingDetector.app(for: "com.google.Chrome.helper.renderer"), "com.google.Chrome")
        XCTAssertEqual(MeetingDetector.source(for: "com.google.Chrome.helper.renderer"), "browser")
        XCTAssertEqual(MeetingDetector.source(for: "com.apple.WebKit.GPU"), "browser")
        XCTAssertEqual(MeetingDetector.source(for: "com.microsoft.teams2.helper"), "teams")

        // Lookalike prefix without dot boundary must not match.
        XCTAssertNil(MeetingDetector.app(for: "us.zoom.xos2"))
        XCTAssertNil(MeetingDetector.source(for: "com.spotify.client"))
    }

    func testDecodeEngineConfigMatchesEngineJsonContract() throws {
        let json = """
        {
          "notes_dir": "/Users/test/Documents/tape",
          "retention_days": 14,
          "aec": false,
          "offline_aec": true,
          "default_profile": "interviews",
          "profiles": {
            "local": {"backend": "local", "model": "mlx-community/parakeet-tdt-0.6b-v3", "options": {}},
            "interviews": {
              "backend": "deepgram",
              "model": "nova-3",
              "options": {"diarize": true, "api_key": "dg_123"}
            }
          },
          "backends": {
            "deepgram": {
              "label": "Deepgram (cloud)",
              "fields": [
                {"key": "model", "label": "Model", "type": "text", "default": "nova-3"},
                {"key": "api_key", "label": "API key", "type": "secret", "env_key": "DEEPGRAM_API_KEY"},
                {"key": "diarize", "label": "Separate far-side speakers", "type": "bool", "default": true}
              ]
            }
          }
        }
        """
        let cfg = try decodeEngineConfig(from: Data(json.utf8))
        XCTAssertEqual(cfg.notesDir, "/Users/test/Documents/tape")
        XCTAssertEqual(cfg.retentionDays, 14)
        XCTAssertFalse(cfg.aec)
        XCTAssertTrue(cfg.offlineAec)
        XCTAssertEqual(cfg.defaultProfile, "interviews")
        XCTAssertEqual(cfg.profileNames, ["interviews", "local"])
        XCTAssertEqual(cfg.profiles["interviews"]?.options["diarize"], .bool(true))
        XCTAssertEqual(cfg.profiles["interviews"]?.options["api_key"], .string("dg_123"))
        XCTAssertEqual(cfg.backends["deepgram"]?.fields[1].type, "secret")
        XCTAssertEqual(cfg.backends["deepgram"]?.fields[1].envKey, "DEEPGRAM_API_KEY")
        XCTAssertEqual(cfg.backends["deepgram"]?.fields[2].defaultValue, .bool(true))
    }

    func testDecodeEngineConfigSupportsNestedArrayAndObjectOptions() throws {
        let json = """
        {
          "notes_dir": "/tmp/notes",
          "retention_days": 7,
          "aec": false,
          "offline_aec": true,
          "default_profile": "local",
          "profiles": {
            "local": {"backend": "local", "model": "m", "options": {}},
            "custom": {
              "backend": "deepgram",
              "model": "nova-3",
              "options": {
                "keyterms": ["Kubernetes", "PostgreSQL"],
                "extra": {"retries": 2, "enabled": true}
              }
            }
          },
          "backends": {}
        }
        """
        let cfg = try decodeEngineConfig(from: Data(json.utf8))
        XCTAssertEqual(cfg.profiles["custom"]?.options["keyterms"],
                       .array([.string("Kubernetes"), .string("PostgreSQL")]))
        XCTAssertEqual(cfg.profiles["custom"]?.options["extra"],
                       .object(["retries": .int(2), "enabled": .bool(true)]))
    }

    func testRedactEngineArgumentsNeverLeaksSecretValues() {
        let redacted = redactEngineArguments([
            "config", "set",
            "profiles.interviews.api_key", "super_secret_token_123",
            "profiles.interviews.model", "nova-3",
        ])
        XCTAssertFalse(redacted.contains("super_secret_token_123"))
        XCTAssertFalse(redacted.contains("nova-3"))
        XCTAssertEqual(redacted, "config set profiles.interviews.api_key, profiles.interviews.model")

        XCTAssertEqual(redactEngineArguments(["config", "set", "--stdin"]), "config set --stdin")
        XCTAssertEqual(redactEngineArguments(["config", "remove-profile", "interviews"]),
                       "config remove-profile interviews")
    }

    func testConfigSetInputEncodesPairsAsJsonArray() throws {
        let data = try configSetInput(pairs: [
            ("profiles.work.api_key", "k\"with\\special"),
            ("default_profile", "work"),
        ])
        let decoded = try JSONDecoder().decode([[String]].self, from: data)
        XCTAssertEqual(decoded, [
            ["profiles.work.api_key", "k\"with\\special"],
            ["default_profile", "work"],
        ])
    }

    func testRecordOutputStreamsChunksAndCapturesTail() {
        let pipe = Pipe()
        let exp = expectation(description: "received stopped line")
        var streamed: [String] = []
        let output = RecordOutput(pipe) { line in
            streamed.append(line)
            if line == "stopped: quiet" { exp.fulfill() }
        }
        pipe.fileHandleForWriting.write(Data("stop".utf8))
        pipe.fileHandleForWriting.write(Data("ped: quiet\n/tmp/note.md".utf8))
        try? pipe.fileHandleForWriting.close()

        wait(for: [exp], timeout: 2)
        let all = output.finish()
        XCTAssertEqual(streamed, ["stopped: quiet"])
        XCTAssertEqual(all, ["stopped: quiet", "/tmp/note.md"])
    }

    func testRepoRootContainsPyproject() {
        let pyproject = repoRoot.appendingPathComponent("pyproject.toml")
        XCTAssertTrue(FileManager.default.fileExists(atPath: pyproject.path),
                      "expected pyproject.toml at \(pyproject.path)")
    }
}
