import Foundation

// MARK: - engine location, resolved at runtime (abra's convention)
// $TAPE_ENGINE_DIR → ~/.tape/engine (future install location) → dev checkout.

let repoRoot: URL = {
    let fm = FileManager.default
    if let p = ProcessInfo.processInfo.environment["TAPE_ENGINE_DIR"] {
        return URL(fileURLWithPath: (p as NSString).expandingTildeInPath)
    }
    let installed = fm.homeDirectoryForCurrentUser.appendingPathComponent(".tape/engine")
    if fm.fileExists(atPath: installed.appendingPathComponent("pyproject.toml").path) {
        return installed
    }
    #if DEBUG
    return URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent()  // TapeBarCore
        .deletingLastPathComponent()  // Sources
        .deletingLastPathComponent()  // mac
        .deletingLastPathComponent()  // shells
        .deletingLastPathComponent()  // repo root
    #else
    return installed
    #endif
}()

let configPath = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent(".tape/config.toml")

// Append-only shell log — Finder-launched apps have no visible stderr.
let shellLog: FileHandle = {
    let url = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Logs/tapebar.log")
    if !FileManager.default.fileExists(atPath: url.path) {
        FileManager.default.createFile(atPath: url.path, contents: nil)
    }
    guard let h = try? FileHandle(forWritingTo: url) else { return .standardError }
    _ = try? h.seekToEnd()
    return h
}()

func slog(_ message: String) {
    shellLog.write(Data("[\(ISO8601DateFormatter().string(from: Date()))] \(message)\n".utf8))
}

func findUv() -> String? {
    let home = FileManager.default.homeDirectoryForCurrentUser.path
    return ["/opt/homebrew/bin/uv", "/usr/local/bin/uv", "\(home)/.local/bin/uv"]
        .first { FileManager.default.isExecutableFile(atPath: $0) }
}

/// Build a `tape …` invocation against the resolved engine.
func tapeProcess(_ arguments: [String]) throws -> Process {
    guard let uv = findUv() else {
        throw NSError(domain: "tapebar", code: 1, userInfo: [
            NSLocalizedDescriptionKey: "uv not found — install it (brew install uv)"])
    }
    let p = Process()
    p.currentDirectoryURL = repoRoot
    p.executableURL = URL(fileURLWithPath: uv)
    p.arguments = ["run", "--no-sync", "--extra", "local", "tape"] + arguments
    var env = ProcessInfo.processInfo.environment
    let bundledTapecap = Bundle.main.bundleURL
        .appendingPathComponent("Contents/Helpers/tapecap").path
    if FileManager.default.isExecutableFile(atPath: bundledTapecap) {
        env["TAPE_TAPECAP_PATH"] = bundledTapecap
    }
    p.environment = env
    return p
}

/// Redact values in `config set` arguments before writing to `tapebar.log`
/// so secret-typed fields (API keys) can never appear in logs.
func redactEngineArguments(_ arguments: [String]) -> String {
    if arguments.count >= 2, arguments[0] == "config", arguments[1] == "set" {
        let rest = Array(arguments.dropFirst(2))
        if rest == ["--stdin"] {
            return "config set --stdin"
        }
        let keys = stride(from: 0, to: rest.count, by: 2).map { rest[$0] }
        return keys.isEmpty ? "config set" : "config set " + keys.joined(separator: ", ")
    }
    return arguments.joined(separator: " ")
}

/// Encode [(key, value)] pairs as JSON for `tape config set --stdin`, keeping
/// secret values off command-line argv (and out of `ps` and logs).
func configSetInput(pairs: [(String, String)]) throws -> Data {
    let array = pairs.map { [$0.0, $0.1] }
    return try JSONEncoder().encode(array)
}

// MARK: - typed engine config (the engine owns config; we only render it)

enum JSONValue: Codable, Equatable {
    case bool(Bool)
    case int(Int)
    case double(Double)
    case string(String)
    case array([JSONValue])
    case object([String: JSONValue])
    case null

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let value = try? container.decode(Bool.self) {
            self = .bool(value)
        } else if let value = try? container.decode(Int.self) {
            self = .int(value)
        } else if let value = try? container.decode(Double.self) {
            self = .double(value)
        } else if let value = try? container.decode(String.self) {
            self = .string(value)
        } else if let value = try? container.decode([JSONValue].self) {
            self = .array(value)
        } else if let value = try? container.decode([String: JSONValue].self) {
            self = .object(value)
        } else {
            throw DecodingError.typeMismatch(
                JSONValue.self,
                DecodingError.Context(codingPath: decoder.codingPath, debugDescription: "Unsupported JSON value"))
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .bool(let value): try container.encode(value)
        case .int(let value): try container.encode(value)
        case .double(let value): try container.encode(value)
        case .string(let value): try container.encode(value)
        case .array(let value): try container.encode(value)
        case .object(let value): try container.encode(value)
        case .null: try container.encodeNil()
        }
    }

    var boolValue: Bool? {
        if case .bool(let value) = self { return value }
        return nil
    }

    var stringValue: String? {
        switch self {
        case .string(let value): return value
        case .int(let value): return String(value)
        case .double(let value): return String(value)
        case .bool(let value): return value ? "true" : "false"
        case .array, .object, .null: return nil
        }
    }
}

struct BackendField: Codable, Equatable {
    let key: String
    let label: String
    let type: String
    let defaultValue: JSONValue?
    let placeholder: String?
    let help: String?
    let envKey: String?

    enum CodingKeys: String, CodingKey {
        case key, label, type, placeholder, help
        case defaultValue = "default"
        case envKey = "env_key"
    }
}

struct BackendManifest: Codable, Equatable {
    let label: String
    let fields: [BackendField]
}

struct ProfileDetail: Codable, Equatable {
    var backend: String
    var model: String
    var options: [String: JSONValue]
}

struct EngineConfig: Codable, Equatable {
    let notesDir: String
    let retentionDays: Int
    let aec: Bool
    let offlineAec: Bool
    let defaultProfile: String
    let profiles: [String: ProfileDetail]
    let backends: [String: BackendManifest]

    var profileNames: [String] { profiles.keys.sorted() }

    enum CodingKeys: String, CodingKey {
        case notesDir = "notes_dir"
        case retentionDays = "retention_days"
        case aec
        case offlineAec = "offline_aec"
        case defaultProfile = "default_profile"
        case profiles
        case backends
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        notesDir = try container.decode(String.self, forKey: .notesDir)
        retentionDays = try container.decodeIfPresent(Int.self, forKey: .retentionDays) ?? 7
        aec = try container.decodeIfPresent(Bool.self, forKey: .aec) ?? false
        offlineAec = try container.decodeIfPresent(Bool.self, forKey: .offlineAec) ?? true
        defaultProfile = try container.decode(String.self, forKey: .defaultProfile)
        profiles = try container.decode([String: ProfileDetail].self, forKey: .profiles)
        backends = try container.decodeIfPresent([String: BackendManifest].self, forKey: .backends) ?? [:]
    }
}

func decodeEngineConfig(from data: Data) throws -> EngineConfig {
    try JSONDecoder().decode(EngineConfig.self, from: data)
}

func loadEngineConfig() -> EngineConfig? {
    guard let p = try? tapeProcess(["config", "--json"]) else { return nil }
    let out = Pipe()
    p.standardOutput = out
    p.standardError = shellLog
    do { try p.run() } catch { slog("config: \(error)"); return nil }
    let data = out.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    guard p.terminationStatus == 0 else {
        slog("config: engine exited with status \(p.terminationStatus)")
        return nil
    }
    do {
        return try decodeEngineConfig(from: data)
    } catch {
        slog("config: engine returned unusable output (\(error))")
        return nil
    }
}

/// A `tape record` stdout, read as it arrives. The engine announces a
/// recording that stopped itself ("stopped: …") before it transcribes, and
/// ends with the note path. Lines collect off the main thread; `finish()`
/// waits for EOF so no line is lost to a termination-handler race.
final class RecordOutput {
    private let lock = NSLock()
    private var lines: [String] = []
    private var partial = Data()
    private let eof = DispatchSemaphore(value: 0)

    init(_ pipe: Pipe, onLine: @escaping (String) -> Void) {
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard let self else { return }
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                self.eof.signal()
                return
            }
            self.lock.lock()
            self.partial.append(chunk)
            var complete: [String] = []
            while let newline = self.partial.firstIndex(of: UInt8(ascii: "\n")) {
                let line = String(decoding: self.partial[..<newline], as: UTF8.self)
                self.partial.removeSubrange(...newline)
                complete.append(line)
            }
            self.lines += complete
            self.lock.unlock()
            complete.forEach(onLine)
        }
    }

    /// Every line, once the process has exited and the pipe hit EOF.
    func finish() -> [String] {
        _ = eof.wait(timeout: .now() + 5)
        lock.lock()
        defer { lock.unlock() }
        let tail = String(decoding: partial, as: UTF8.self)
        return tail.isEmpty ? lines : lines + [tail]
    }
}
