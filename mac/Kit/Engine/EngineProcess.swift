import Foundation

/// The engine process the app started, with its output appended to a log.
final class EngineProcess: EngineHandle, @unchecked Sendable {  // Process's isRunning, pid and terminate are thread-safe
    static var logURL: URL {
        URL(fileURLWithPath: NSHomeDirectory()).appending(path: "Library/Logs/VoiceStudio/engine.log")
    }

    private let process: Process
    private let log: URL
    private let logStart: UInt64

    private init(process: Process, log: URL, logStart: UInt64) {
        self.process = process
        self.log = log
        self.logStart = logStart
    }

    var isRunning: Bool { process.isRunning }

    static func launch(_ command: EngineCommand, log: URL,
                       onExit: @escaping @Sendable (Int32) -> Void) throws -> EngineProcess {
        let folder = log.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        if let size = (try? FileManager.default.attributesOfItem(atPath: log.path))?[.size] as? Int, size > 10_000_000 {
            rename(log.path, folder.appending(path: "engine.1.log").path)  // replaces the previous engine.1.log
        }
        let fd = open(log.path, O_WRONLY | O_APPEND | O_CREAT, 0o644)
        guard fd >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        let output = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        let logStart = try output.seekToEnd()

        let process = Process()
        process.executableURL = command.executable
        process.arguments = command.arguments
        process.environment = command.environment
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = output
        process.standardError = output
        process.terminationHandler = { onExit($0.terminationStatus) }
        try process.run()
        try? output.close()  // the engine has its own copy
        return EngineProcess(process: process, log: log, logStart: logStart)
    }

    /// SIGTERM, then SIGKILL if it is still running 5 s later.
    func stop() async {
        guard process.isRunning else { return }
        process.terminate()
        if await exited(within: .seconds(5)) { return }
        kill(process.processIdentifier, SIGKILL)
        _ = await exited(within: .seconds(2))
    }

    private func exited(within limit: Duration) async -> Bool {
        let deadline = ContinuousClock.now + limit
        while process.isRunning && ContinuousClock.now < deadline { try? await Task.sleep(for: .milliseconds(50)) }
        return !process.isRunning
    }

    /// The last 20 lines this run wrote.
    func logTail() -> String { Self.tail(log, lines: 20, from: logStart) }

    static func tail(_ log: URL, lines: Int, from start: UInt64 = 0) -> String {
        guard let handle = try? FileHandle(forReadingFrom: log) else { return "" }
        defer { try? handle.close() }
        let end = (try? handle.seekToEnd()) ?? 0
        try? handle.seek(toOffset: max(start, end > 65_536 ? end - 65_536 : 0))
        let text = String(decoding: (try? handle.readToEnd()) ?? Data(), as: UTF8.self)
        return text.split(separator: "\n").suffix(lines).joined(separator: "\n")
    }
}
