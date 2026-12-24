import Foundation

public struct EngineCommand: Equatable, Sendable {
    public var executable: URL
    public var arguments: [String]
    public var environment: [String: String]
}

enum EngineSetupError: Error, Equatable {
    case notFound(path: String)
}

enum EngineConfig {
    static let defaultPort = 8765

    static func engineDir(defaults: UserDefaults, bundle: Bundle) -> URL {
        let path = defaults.string(forKey: "engine.dir").flatMap { $0.isEmpty ? nil : $0 }
            ?? bundle.object(forInfoDictionaryKey: "VSEngineDir") as? String ?? ""
        return URL(fileURLWithPath: path, isDirectory: true).standardizedFileURL
    }

    static func port(defaults: UserDefaults) -> Int {
        let port = defaults.integer(forKey: "engine.port")
        return (1024...65535).contains(port) ? port : defaultPort
    }

    static func command(engineDir: URL, port: Int, base: [String: String],
                        parentPID: Int32) throws(EngineSetupError) -> EngineCommand {
        let script = engineDir.appending(path: ".venv/bin/voicestudio")
        guard FileManager.default.isExecutableFile(atPath: script.path) else { throw .notFound(path: engineDir.path) }
        var environment = base
        environment["VS_PORT"] = String(port)
        environment["VS_NO_BROWSER"] = "1"
        environment["VS_PARENT_PID"] = String(parentPID)
        environment["PYTHONUNBUFFERED"] = "1"
        // A Finder-launched app gets /usr/bin:/bin:/usr/sbin:/sbin, where ffmpeg isn't
        environment["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + (base["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin")
        return EngineCommand(executable: script, arguments: [], environment: environment)
    }

    /// The lock every running engine holds on the Voice Studio folders (server.main: `<VS_RENDERS_DIR>/.engine.lock`).
    static var foldersLock: URL {
        let renders = ProcessInfo.processInfo.environment["VS_RENDERS_DIR"].flatMap { $0.isEmpty ? nil : $0 }
            ?? NSHomeDirectory() + "/Library/Application Support/VoiceStudio/renders"
        return URL(fileURLWithPath: renders).appending(path: ".engine.lock")
    }
}
