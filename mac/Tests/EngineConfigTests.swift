import Foundation
import Testing
@testable import VoiceStudioKit

private func tempDir() throws -> URL {
    let dir = FileManager.default.temporaryDirectory.appending(path: "vs-tests-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    return dir
}

private func makeScript(in engineDir: URL, executable: Bool = true) throws -> URL {
    let bin = engineDir.appending(path: ".venv/bin")
    try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
    let script = bin.appending(path: "voicestudio")
    try "#!/bin/sh\n".write(to: script, atomically: true, encoding: .utf8)
    try FileManager.default.setAttributes([.posixPermissions: executable ? 0o755 : 0o644], ofItemAtPath: script.path)
    return script
}

private func withDefaults(_ body: (UserDefaults) throws -> Void) rethrows {
    let name = "vs-tests-\(UUID().uuidString)"
    let defaults = UserDefaults(suiteName: name)!
    defer { defaults.removePersistentDomain(forName: name) }
    try body(defaults)
}

@Test func commandFindsTheVenvScript() throws {
    let dir = try tempDir()
    let script = try makeScript(in: dir)
    let command = try EngineConfig.command(engineDir: dir, port: 8765, base: [:], parentPID: 1)
    #expect(command.executable.path == script.path)
    #expect(command.arguments == [])
}

@Test func commandMissingScriptIsNotSetUp() throws {
    let dir = try tempDir()
    #expect(throws: EngineSetupError.notFound(path: dir.path)) {
        try EngineConfig.command(engineDir: dir, port: 8765, base: [:], parentPID: 1)
    }
    _ = try makeScript(in: dir, executable: false)
    #expect(throws: EngineSetupError.notFound(path: dir.path)) {
        try EngineConfig.command(engineDir: dir, port: 8765, base: [:], parentPID: 1)
    }
}

@Test func commandEnvironment() throws {
    let dir = try tempDir()
    _ = try makeScript(in: dir)
    let base = ["PATH": "/usr/bin:/bin", "HOME": "/Users/someone", "LANG": "en_GB.UTF-8"]
    let env = try EngineConfig.command(engineDir: dir, port: 9123, base: base, parentPID: 4242).environment
    #expect(env["VS_PORT"] == "9123")
    #expect(env["VS_NO_BROWSER"] == "1")
    #expect(env["VS_PARENT_PID"] == "4242")
    #expect(env["PYTHONUNBUFFERED"] == "1")
    #expect(env["PATH"] == "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
    #expect(env["HOME"] == "/Users/someone")
    #expect(env["LANG"] == "en_GB.UTF-8")
}

@Test func portSettingValidated() {
    withDefaults { defaults in
        #expect(EngineConfig.port(defaults: defaults) == 8765)
        for (value, port) in [(9000, 9000), (1024, 1024), (65535, 65535), (80, 8765), (70000, 8765), (0, 8765)] {
            defaults.set(value, forKey: "engine.port")
            #expect(EngineConfig.port(defaults: defaults) == port)
        }
    }
}

@Test func engineDirIsStandardized() throws {
    let bundleDir = try tempDir().appending(path: "Fake.app")
    let contents = bundleDir.appending(path: "Contents")
    try FileManager.default.createDirectory(at: contents, withIntermediateDirectories: true)
    let info = try PropertyListSerialization.data(fromPropertyList: ["VSEngineDir": "/Users/x/repo/mac/../engine"],
                                                  format: .xml, options: 0)
    try info.write(to: contents.appending(path: "Info.plist"))
    let bundle = try #require(Bundle(url: bundleDir))
    withDefaults { defaults in
        #expect(EngineConfig.engineDir(defaults: defaults, bundle: bundle).path == "/Users/x/repo/engine")
        defaults.set("/Users/x/other/./engine", forKey: "engine.dir")
        #expect(EngineConfig.engineDir(defaults: defaults, bundle: bundle).path == "/Users/x/other/engine")
    }
}

@Test func foldersLockIsTheEnginesLock() {
    // server.main: VS_RENDERS_DIR (inherited from the app) or its default
    let renders = ProcessInfo.processInfo.environment["VS_RENDERS_DIR"].flatMap { $0.isEmpty ? nil : $0 }
        ?? NSHomeDirectory() + "/Library/Application Support/VoiceStudio/renders"
    #expect(EngineConfig.foldersLock.path == renders + "/.engine.lock")
}
