import AppKit
import Observation

/// The app's one model: it lives as long as the app, whatever its windows do.
@MainActor @Observable public final class AppModel {
    public let engine: EngineSupervisor
    public let web: WebStore
    public let dictation: DictationController
    /// Opens the main window; set by the window itself, used when the Dock icon is clicked with no window open.
    @ObservationIgnored public var openMainWindow: (() -> Void)?

    public init() {
        let engine = EngineSupervisor(
            port: { EngineConfig.port(defaults: .standard) },
            command: { port throws(EngineSetupError) in
                try EngineConfig.command(engineDir: EngineConfig.engineDir(defaults: .standard, bundle: .main),
                                         port: port, base: ProcessInfo.processInfo.environment, parentPID: getpid())
            },
            probe: { await EngineRPC.probe(port: $0, session: EngineRPC.session) },
            foldersInUse: { FolderLock.heldByAnotherEngine(EngineConfig.foldersLock) },
            launch: { try EngineProcess.launch($0, log: EngineProcess.logURL, onExit: $1) },
            clock: ContinuousClock())
        let web = WebStore()
        self.engine = engine
        self.web = web
        dictation = DictationController(
            recorder: Recorder(),
            transcribe: { wav, port, language throws(DictateError) in
                try await SpeechClient.transcribe(wav, port: port, language: language, session: EngineRPC.session)
            },
            type: { await Typist.type($0) },
            secureInputActive: { Typist.secureInputActive },
            characterBeforeCaret: { Spacing.characterBeforeCaret() },
            frontmostApp: { NSWorkspace.shared.frontmostApplication?.bundleIdentifier },
            remember: { await web.rememberDictation($0) },
            port: { engine.port },
            micAllowed: { await Permissions.requestMicrophone() },
            accessibilityGranted: { Permissions.accessibilityGranted },
            listen: { preset, onAction in
                let tap = EventTap(machine: HotkeyMachine(preset: preset), onAction: onAction)
                return tap.start() ? tap.stop : nil
            },
            defaults: .standard,
            clock: ContinuousClock())
        followEngine()
        // Not a window's .task: closing the window mid-start would cancel it, and the start loop's sleeps with it
        Task { await engine.start() }
    }

    /// Loads or reloads the page each time the engine becomes ready, with or without a window open.
    private func followEngine() {
        let port = withObservationTracking { engine.port } onChange: { [weak self] in
            Task { @MainActor in self?.followEngine() }
        }
        if let port { web.open(port: port) }
    }
}
