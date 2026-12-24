import Foundation
import Synchronization
import Testing
@testable import VoiceStudioKit

/// Every sleep returns at once and moves time forward by its length.
private final class TestClock: Clock {
    struct Instant: InstantProtocol {
        var offset: Duration
        func advanced(by duration: Duration) -> Instant { Instant(offset: offset + duration) }
        func duration(to other: Instant) -> Duration { other.offset - offset }
        static func < (a: Instant, b: Instant) -> Bool { a.offset < b.offset }
    }

    let elapsed = Mutex(Duration.zero)
    var now: Instant { Instant(offset: elapsed.withLock { $0 }) }
    var minimumResolution: Duration { .zero }

    func sleep(until deadline: Instant, tolerance: Duration?) async throws {
        try Task.checkCancellation()
        elapsed.withLock { $0 = max($0, deadline.offset) }
        await Task.yield()
    }
}

private final class FakeEngine: EngineHandle {
    let stops = Mutex(0)
    func stop() async { stops.withLock { $0 += 1 } }
    func logTail() -> String { "Traceback: boom" }
}

private let engineCommand = EngineCommand(executable: URL(fileURLWithPath: "/repo/engine/.venv/bin/voicestudio"),
                                          arguments: [], environment: ["VS_PORT": "8765"])

/// What the stubs answer; scripted probes first, then `otherwise`.
@MainActor private final class Script {
    var port = 8765
    var probes: [ProbeResult] = []
    var otherwise = ProbeResult.voiceStudio(version: "0.4.0")
    var probedPorts: [Int] = []
    var foldersInUse = false
    var commandError: EngineSetupError?
    var launchFails = false
    var exitOnLaunch: Int32?
    var launched: [EngineCommand] = []
    var exits: [@Sendable (Int32) -> Void] = []
    var engines: [FakeEngine] = []
    let clock = TestClock()

    var probed: Int { probedPorts.count }

    func supervisor() -> EngineSupervisor {
        EngineSupervisor(
            port: { self.port },
            command: { _ throws(EngineSetupError) in
                if let error = self.commandError { throw error }
                return engineCommand
            },
            probe: { port in
                self.probedPorts.append(port)
                return self.probes.isEmpty ? self.otherwise : self.probes.removeFirst()
            },
            foldersInUse: { self.foldersInUse },
            launch: { command, onExit in
                if self.launchFails { throw CocoaError(.executableLoad) }
                self.launched.append(command)
                self.exits.append(onExit)
                let engine = FakeEngine()
                self.engines.append(engine)
                if let code = self.exitOnLaunch { onExit(code) }
                return engine
            },
            clock: clock)
    }
}

private let vs = ProbeResult.voiceStudio(version: "0.4.0")

/// Waits (in real time) for the supervisor's tasks to get somewhere.
@MainActor private func until(_ condition: () -> Bool) async -> Bool {
    let deadline = Date().addingTimeInterval(5)
    while !condition() && Date() < deadline { try? await Task.sleep(for: .milliseconds(2)) }
    return condition()
}

@MainActor @Suite struct EngineSupervisorTests {
    @Test func attachesToRunningEngineAndNeverStopsIt() async {
        let script = Script()
        script.probes = [vs]
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .ready(port: 8765, owned: false))
        #expect(supervisor.port == 8765)
        await supervisor.stopForQuit()
        #expect(script.launched.isEmpty && script.engines.isEmpty)
    }

    @Test func otherProgramOnPortFails() async {
        let script = Script()
        script.port = 9123
        script.probes = [.other]
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .failed(.portTaken(port: 9123)))
        #expect(script.probedPorts == [9123])
        #expect(supervisor.port == nil)
        #expect(script.launched.isEmpty)
    }

    @Test func slowProbeIsRetriedBeforePortTaken() async {
        let script = Script()
        script.probes = [.slow, .slow, .slow, .free]
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .failed(.portTaken(port: 8765)))
        #expect(script.probed == 3)

        let second = Script()
        second.probes = [.slow, .slow, vs]
        let attached = second.supervisor()
        await attached.start()
        #expect(attached.state == .ready(port: 8765, owned: false))
        await attached.stopForQuit()
    }

    @Test func refusesWhenAnotherEngineHoldsTheFolders() async {
        let script = Script()
        script.probes = [.free]
        script.foldersInUse = true
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .failed(.otherEngine))
        #expect(script.launched.isEmpty)
    }

    @Test func launchErrorIsNotSetUp() async {
        let script = Script()
        script.otherwise = .free
        script.launchFails = true
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .failed(.notSetUp(path: "/repo/engine")))

        script.launchFails = false
        script.commandError = .notFound(path: "/somewhere/engine")
        await supervisor.restart()
        #expect(supervisor.state == .failed(.notSetUp(path: "/somewhere/engine")))
        #expect(script.launched.isEmpty)
    }

    @Test func launchesWhenFreeAndWaitsForPing() async {
        let script = Script()
        script.probes = [.free, .free, .free, vs]
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .ready(port: 8765, owned: true))
        #expect(script.launched == [engineCommand])
        #expect(script.probed == 4)
        #expect(script.clock.elapsed.withLock { $0 } == .milliseconds(500))  // probed every 0.25 s
        await supervisor.stopForQuit()
        #expect(script.engines[0].stops.withLock { $0 } == 1)
    }

    @Test func timesOutAfter60s() async {
        let script = Script()
        script.otherwise = .free
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .failed(.timedOut(log: "Traceback: boom")))
        #expect(script.engines[0].stops.withLock { $0 } == 1)
        let waited = script.clock.elapsed.withLock { $0 }
        #expect(waited >= .seconds(60) && waited <= .seconds(61))
    }

    @Test func exitBeforeReadyFails() async {
        let script = Script()
        script.otherwise = .free
        script.exitOnLaunch = 3
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .failed(.exited(code: 3, log: "Traceback: boom")))
        #expect(script.clock.elapsed.withLock { $0 } < .seconds(60))
    }

    @Test func exitAfterReadyFails() async {
        let script = Script()
        script.probes = [.free, vs]
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .ready(port: 8765, owned: true))
        script.exits[0](1)
        #expect(await until { supervisor.state == .failed(.exited(code: 1, log: "Traceback: boom")) })
        #expect(supervisor.port == nil)
    }

    @Test func oneMissedProbeIsNotLost() async {
        let script = Script()
        script.probes = [.free, vs]
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .ready(port: 8765, owned: true))

        // a refused connection to our own running engine, then slow answers: two misses in a row at most
        script.probes = [.free, vs, .slow, .other, vs, .slow]
        let target = script.probed + script.probes.count + 1
        #expect(await until { script.probed >= target })
        #expect(supervisor.state == .ready(port: 8765, owned: true))

        script.probes = [.slow, .slow, .slow]
        #expect(await until { supervisor.state == .failed(.lost) })
        #expect(script.engines[0].stops.withLock { $0 } == 0)  // the watcher never stops it; Try Again does
    }

    @Test func lostWhenAttachedEngineGoesAway() async {
        let script = Script()
        script.probes = [vs]
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .ready(port: 8765, owned: false))
        script.probes = [.free]
        #expect(await until { supervisor.state == .failed(.lost) })
    }

    @Test func restartLaunchesAgain() async {
        let script = Script()
        script.probes = [.free, vs]
        let supervisor = script.supervisor()
        await supervisor.start()
        #expect(supervisor.state == .ready(port: 8765, owned: true))

        script.probes = [.free, vs]
        await supervisor.restart()
        #expect(script.engines[0].stops.withLock { $0 } == 1)
        #expect(script.launched.count == 2)
        #expect(supervisor.state == .ready(port: 8765, owned: true))
        script.exits[0](0)  // the first engine's exit, arriving late, changes nothing
        try? await Task.sleep(for: .milliseconds(50))
        #expect(supervisor.state == .ready(port: 8765, owned: true))
        await supervisor.stopForQuit()
        #expect(script.engines[1].stops.withLock { $0 } == 1)
    }
}
