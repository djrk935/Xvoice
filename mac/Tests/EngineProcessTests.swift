import Foundation
import Testing
@testable import VoiceStudioKit

private func tempDir() throws -> URL {
    let dir = FileManager.default.temporaryDirectory.appending(path: "vs-tests-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    return dir
}

private func script(_ body: String, in dir: URL) throws -> EngineCommand {
    let url = dir.appending(path: "engine.sh")
    try "#!/bin/sh\n\(body)\n".write(to: url, atomically: true, encoding: .utf8)
    try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
    return EngineCommand(executable: url, arguments: [], environment: ["PATH": "/usr/bin:/bin"])
}

private func exits() -> (AsyncStream<Int32>, @Sendable (Int32) -> Void) {
    let (stream, continuation) = AsyncStream.makeStream(of: Int32.self)
    return (stream, { continuation.yield($0) })
}

private func eventually(_ seconds: Double = 5, _ condition: () -> Bool) async -> Bool {
    let deadline = Date().addingTimeInterval(seconds)
    while !condition() && Date() < deadline { try? await Task.sleep(for: .milliseconds(20)) }
    return condition()
}

@Test func processLogsAndReportsExit() async throws {
    let dir = try tempDir()
    let log = dir.appending(path: "logs/engine.log")
    try FileManager.default.createDirectory(at: log.deletingLastPathComponent(), withIntermediateDirectories: true)
    try "a line from an earlier run\n".write(to: log, atomically: true, encoding: .utf8)
    let (codes, onExit) = exits()
    let process = try EngineProcess.launch(try script("echo one\necho two >&2\nexit 3", in: dir), log: log,
                                           onExit: onExit)
    var iterator = codes.makeAsyncIterator()
    #expect(await iterator.next() == 3)
    #expect(!process.isRunning)
    #expect(try String(contentsOf: log, encoding: .utf8) == "a line from an earlier run\none\ntwo\n")
    #expect(process.logTail() == "one\ntwo")  // this run only
    #expect(EngineProcess.tail(log, lines: 2) == "one\ntwo")
}

@Test func bigLogMovesAside() async throws {
    let dir = try tempDir()
    let log = dir.appending(path: "engine.log")
    FileManager.default.createFile(atPath: log.path, contents: nil)
    try FileHandle(forWritingTo: log).truncate(atOffset: 10_000_001)
    let (codes, onExit) = exits()
    _ = try EngineProcess.launch(try script("echo fresh", in: dir), log: log, onExit: onExit)
    var iterator = codes.makeAsyncIterator()
    _ = await iterator.next()
    #expect(try String(contentsOf: log, encoding: .utf8) == "fresh\n")
    let old = try FileManager.default.attributesOfItem(atPath: dir.appending(path: "engine.1.log").path)
    #expect(old[.size] as? Int == 10_000_001)
}

@Test func stopTerminatesThenKills() async throws {
    let dir = try tempDir()
    let log = dir.appending(path: "engine.log")
    let (codes, onExit) = exits()
    let command = try script("trap '' TERM\necho ready\nwhile true; do sleep 0.1; done", in: dir)
    let process = try EngineProcess.launch(command, log: log, onExit: onExit)
    #expect(await eventually { EngineProcess.tail(log, lines: 1) == "ready" })
    let started = Date()
    await process.stop()
    let took = Date().timeIntervalSince(started)
    #expect(!process.isRunning)
    #expect(took >= 4.5 && took < 8, "took \(took) s")
    var iterator = codes.makeAsyncIterator()
    #expect(await iterator.next() == SIGKILL)
}

@Test func stopEndsAnEngineThatHonoursTerm() async throws {
    let dir = try tempDir()
    let (_, onExit) = exits()
    let process = try EngineProcess.launch(try script("echo ready\nexec sleep 30", in: dir),
                                           log: dir.appending(path: "engine.log"), onExit: onExit)
    let started = Date()
    await process.stop()
    #expect(!process.isRunning)
    #expect(Date().timeIntervalSince(started) < 2)
}

@Test func folderLockSeesAHolder() throws {
    let lock = try tempDir().appending(path: "renders/.engine.lock")  // the folder is made on demand
    #expect(!FolderLock.heldByAnotherEngine(lock))
    let fd = open(lock.path, O_RDWR)
    #expect(fd >= 0)
    defer { close(fd) }
    #expect(flock(fd, LOCK_SH) == 0)  // what a running engine holds
    #expect(FolderLock.heldByAnotherEngine(lock))
    flock(fd, LOCK_UN)
    #expect(!FolderLock.heldByAnotherEngine(lock))
}
