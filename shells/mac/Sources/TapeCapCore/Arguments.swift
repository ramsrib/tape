import Darwin
import Foundation

public struct CaptureArguments: Equatable {
    public let output: URL
    public let mode: CaptureSession.Mode
    public let echoCancellation: Bool

    public static let usage = "usage: tapecap --out <meeting-dir> [--mic-only | --sys-only] [--aec]"

    public enum ParseOutcome: Equatable {
        case help
        case run(CaptureArguments)
    }

    public init(output: URL, mode: CaptureSession.Mode, echoCancellation: Bool = false) {
        self.output = output
        self.mode = mode
        self.echoCancellation = echoCancellation
    }

    public static func parse(_ values: [String]) throws -> ParseOutcome {
        var output: URL?
        var mode: CaptureSession.Mode = .both
        var selectedMode = false
        var aec = false
        var index = 0
        while index < values.count {
            switch values[index] {
            case "--out":
                index += 1
                guard index < values.count, !values[index].hasPrefix("--") else {
                    throw CaptureError.message("--out requires a meeting directory")
                }
                guard output == nil else {
                    throw CaptureError.message("--out may only be specified once")
                }
                output = URL(fileURLWithPath: values[index], isDirectory: true)
            case "--aec":
                aec = true
            case "--no-aec":
                aec = false
            case "--mic-only", "--sys-only":
                guard !selectedMode else {
                    throw CaptureError.message("--mic-only and --sys-only are mutually exclusive")
                }
                selectedMode = true
                mode = values[index] == "--mic-only" ? .micOnly : .systemOnly
            case "--help", "-h":
                return .help
            default:
                throw CaptureError.message("unknown argument: \(values[index])")
            }
            index += 1
        }
        guard let output else {
            throw CaptureError.message("missing required --out <meeting-dir>")
        }
        return .run(CaptureArguments(output: output, mode: mode, echoCancellation: aec))
    }
}

public enum TapeCapCLI {
    public static func run(arguments rawArguments: [String] = Array(CommandLine.arguments.dropFirst())) -> Never {
        let arguments: CaptureArguments
        do {
            switch try CaptureArguments.parse(rawArguments) {
            case .help:
                FileHandle.standardError.write(Data("\(CaptureArguments.usage)\n".utf8))
                exit(0)
            case .run(let parsed):
                arguments = parsed
            }
        } catch {
            FileHandle.standardError.write(Data("tapecap: \(error)\n\(CaptureArguments.usage)\n".utf8))
            exit(2)
        }

        do {
            signal(SIGINT, SIG_IGN)
            signal(SIGTERM, SIG_IGN)
            let signalQueue = DispatchQueue(label: "tape.tapecap.signals")
            let interruptSource = DispatchSource.makeSignalSource(signal: SIGINT, queue: signalQueue)
            let terminateSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: signalQueue)
            let session = CaptureSession(output: arguments.output, mode: arguments.mode,
                                         echoCancellation: arguments.echoCancellation)
            var stopping = false
            let stop: () -> Void = {
                guard !stopping else { return }
                stopping = true
                session.stop { result in
                    switch result {
                    case .success: exit(0)
                    case .failure(let error):
                        FileHandle.standardError.write(Data("tapecap: shutdown failed: \(error)\n".utf8))
                        exit(1)
                    }
                }
            }
            interruptSource.setEventHandler(handler: stop)
            terminateSource.setEventHandler(handler: stop)
            interruptSource.resume()
            terminateSource.resume()

            try session.start()
            dispatchMain()
        } catch {
            FileHandle.standardError.write(Data("tapecap: \(error)\n".utf8))
            exit(1)
        }
    }
}
