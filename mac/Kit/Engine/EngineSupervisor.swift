import Foundation
import Observation

/// What the supervisor needs from an engine it started: `EngineProcess` in the app, a fake in tests.
protocol EngineHandle: AnyObject, Sendable {
    func stop() async
    func logTail() -> String
}

/// Attaches to a Voice Studio engine already on the port, or starts one and watches it.
@MainActor @Observable public final class EngineSupervisor {
    public enum State: Equatable, Sendable {
        case starting, ready(port: Int, owned: Bool), failed(Failure)
    }

    public enum Failure: Equatable, Sendable {
        case notSetUp(path: String), portTaken(port: Int), otherEngine, exited(code: Int32, log: String),
             timedOut(log: String), lost
    }

    public private(set) var state = State.starting

    /// The port of the engine that is ready.
    public var port: Int? {
        if case .ready(let port, _) = state { port } else { nil }
    }

    @ObservationIgnored private let portSetting: @MainActor () -> Int
    @ObservationIgnored private let command: @MainActor (Int) throws(EngineSetupError) -> EngineCommand
    @ObservationIgnored private let probe: @MainActor (Int) async -> ProbeResult
    @ObservationIgnored private let foldersInUse: @MainActor () -> Bool
    @ObservationIgnored private let launch: @MainActor (EngineCommand, @escaping @Sendable (Int32) -> Void) throws
        -> any EngineHandle
    @ObservationIgnored private let clock: any Clock<Duration>

    @ObservationIgnored private var started = false
    @ObservationIgnored private var engine: (any EngineHandle)?  // only an engine this app started
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var exitCode: Int32?
    @ObservationIgnored private var misses = 0
    @ObservationIgnored private var watch: Task<Void, Never>?

    /// `port` and `command` are read at every start, so Settings changes apply after Try Again.
    init(port: @escaping @MainActor () -> Int,
         command: @escaping @MainActor (Int) throws(EngineSetupError) -> EngineCommand,
         probe: @escaping @MainActor (Int) async -> ProbeResult,
         foldersInUse: @escaping @MainActor () -> Bool,
         launch: @escaping @MainActor (EngineCommand, @escaping @Sendable (Int32) -> Void) throws -> any EngineHandle,
         clock: any Clock<Duration>) {
        self.portSetting = port
        self.command = command
        self.probe = probe
        self.foldersInUse = foldersInUse
        self.launch = launch
        self.clock = clock
    }

    /// The first start; later ones go through `restart()`, so a window appearing again never starts a second engine.
    public func start() async {
        guard !started else { return }
        started = true
        await run()
    }

    /// Try Again: stops an engine this app started, then starts again.
    public func restart() async {
        guard state != .starting else { return }
        state = .starting
        await stopEngine()
        await run()
    }

    /// Stops only an engine this app started; one started in a terminal keeps running.
    public func stopForQuit() async {
        await stopEngine()
    }

    private func stopEngine() async {
        watch?.cancel()
        watch = nil
        await engine?.stop()
        engine = nil
    }

    private func run() async {
        state = .starting
        let port = portSetting()
        var found = await probe(port)
        var tries = 1
        while found == .slow && tries < 3 {
            found = await probe(port)
            tries += 1
        }
        switch found {
        case .voiceStudio: return ready(port: port, owned: false)
        case .other, .slow: return fail(.portTaken(port: port))
        case .free: break
        }
        if foldersInUse() { return fail(.otherEngine) }

        let command: EngineCommand
        do {
            command = try self.command(port)
        } catch {
            switch error { case .notFound(let path): return fail(.notSetUp(path: path)) }
        }
        generation += 1
        exitCode = nil
        let generation = generation
        let engine: any EngineHandle
        do {
            engine = try launch(command) { [weak self] code in
                guard let self else { return }
                Task { @MainActor in self.engineExited(code, generation: generation) }
            }
        } catch {
            // The venv script names an absolute interpreter: a moved folder passes the exists check, then fails here
            let engineDir = command.executable.deletingLastPathComponent().deletingLastPathComponent()
                .deletingLastPathComponent()
            return fail(.notSetUp(path: engineDir.path))
        }
        self.engine = engine

        let elapsed = stopwatch(self.clock)
        while true {
            if case .voiceStudio = await probe(port) { return ready(port: port, owned: true) }
            if let code = exitCode { return fail(.exited(code: code, log: engine.logTail())) }
            if elapsed() >= .seconds(60) {
                await engine.stop()
                return fail(.timedOut(log: engine.logTail()))
            }
            try? await self.clock.sleep(for: .milliseconds(250))
        }
    }

    private func engineExited(_ code: Int32, generation: Int) {
        guard generation == self.generation else { return }  // an engine from before a restart
        exitCode = code
        if case .ready(_, owned: true) = state { fail(.exited(code: code, log: engine?.logTail() ?? "")) }
    }

    private func ready(port: Int, owned: Bool) {
        state = .ready(port: port, owned: owned)
        misses = 0
        watch = Task { [weak self, clock = self.clock] in
            while true {
                do { try await clock.sleep(for: .seconds(5)) } catch { return }
                guard let self, !Task.isCancelled else { return }
                await self.check(port: port, owned: owned)
            }
        }
    }

    /// One slow answer never counts as a dead engine: three misses in a row do, or a refused attached engine.
    private func check(port: Int, owned: Bool) async {
        let found = await probe(port)
        guard !Task.isCancelled, state == .ready(port: port, owned: owned) else { return }
        if case .voiceStudio = found {
            misses = 0
            return
        }
        misses += 1
        if misses >= 3 || (!owned && found == .free) { fail(.lost) }
    }

    private func fail(_ failure: Failure) {
        watch?.cancel()
        watch = nil
        state = .failed(failure)
    }
}

/// Time since now on `clock`; opens the `any Clock` so an instant can be kept.
func stopwatch<C: Clock<Duration>>(_ clock: C) -> () -> Duration {
    let start = clock.now
    return { start.duration(to: clock.now) }
}
