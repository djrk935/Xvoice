import Foundation
import Observation

/// Dictate in any app: a take from the shortcut going down to the text typed at the cursor.
@MainActor @Observable public final class DictationController {
    public enum State: Equatable, Sendable { case notSetUp, idle, recording, transcribing, notice(String) }

    public private(set) var state = State.notSetUp
    public private(set) var lastText: String?
    /// True while another app holds Secure Event Input: the shortcut can't be heard then.
    public private(set) var secureInput = false
    public var preset: HotkeyPreset {
        didSet {
            defaults.set(preset.rawValue, forKey: HotkeyPreset.defaultsKey)
            listen()
        }
    }
    public var language: String {
        didSet { defaults.set(language, forKey: "dictate.language") }
    }
    /// A take the engine couldn't transcribe yet (the last one only).
    private var kept: Data?
    public var canRetry: Bool { kept != nil }

    @ObservationIgnored private let recorder: any Recording
    @ObservationIgnored private let transcribe: @MainActor (Data, Int, String) async throws(DictateError) -> String
    @ObservationIgnored private let type: @MainActor (String) async -> Void
    @ObservationIgnored private let secureInputActive: @MainActor () -> Bool
    @ObservationIgnored private let characterBeforeCaret: @MainActor () -> Character?
    @ObservationIgnored private let frontmostApp: @MainActor () -> String?
    @ObservationIgnored private let remember: @MainActor (String) async -> Void
    @ObservationIgnored private let port: @MainActor () -> Int?
    @ObservationIgnored private let micAllowed: @MainActor () async -> Bool
    @ObservationIgnored private let accessibilityGranted: @MainActor () -> Bool
    @ObservationIgnored private let startListening: @MainActor (HotkeyPreset, @escaping @MainActor (HotkeyAction) -> Void)
        -> (@MainActor () -> Void)?
    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private let clock: any Clock<Duration>

    @ObservationIgnored private var stopListening: (@MainActor () -> Void)?
    @ObservationIgnored private var starting = false
    @ObservationIgnored private var autoStop: Task<Void, Never>?
    @ObservationIgnored private var noticeEnds: Task<Void, Never>?
    @ObservationIgnored private var lastTyped: (app: String, elapsed: () -> Duration)?

    /// `listen` starts the shortcut and returns how to stop it, or nil when it can't (no Accessibility).
    init(recorder: any Recording,
         transcribe: @escaping @MainActor (Data, Int, String) async throws(DictateError) -> String,
         type: @escaping @MainActor (String) async -> Void,
         secureInputActive: @escaping @MainActor () -> Bool,
         characterBeforeCaret: @escaping @MainActor () -> Character?,
         frontmostApp: @escaping @MainActor () -> String?,
         remember: @escaping @MainActor (String) async -> Void,
         port: @escaping @MainActor () -> Int?,
         micAllowed: @escaping @MainActor () async -> Bool,
         accessibilityGranted: @escaping @MainActor () -> Bool,
         listen: @escaping @MainActor (HotkeyPreset, @escaping @MainActor (HotkeyAction) -> Void)
            -> (@MainActor () -> Void)?,
         defaults: UserDefaults,
         clock: any Clock<Duration>) {
        self.recorder = recorder
        self.transcribe = transcribe
        self.type = type
        self.secureInputActive = secureInputActive
        self.characterBeforeCaret = characterBeforeCaret
        self.frontmostApp = frontmostApp
        self.remember = remember
        self.port = port
        self.micAllowed = micAllowed
        self.accessibilityGranted = accessibilityGranted
        self.startListening = listen
        self.defaults = defaults
        self.clock = clock
        preset = defaults.string(forKey: HotkeyPreset.defaultsKey).flatMap(HotkeyPreset.init) ?? .fnSpace
        language = defaults.string(forKey: "dictate.language") ?? "auto"
        self.listen()
        watch()
    }

    /// From the shortcut tap, in the order the keys came.
    public func handle(_ action: HotkeyAction) {
        switch action {
        case .none: break
        case .start: Task { await start() }
        case .stop: Task { await stop() }
        case .cancel: Task { cancel() }
        }
    }

    /// Transcribe Last Recording Again: focus has moved on since, so the text is kept, not typed.
    public func retry() async {
        guard let kept, !busy else { return }
        await send(kept, typing: false)
    }

    /// Reads Secure Event Input now (the menu calls it as it opens).
    public func refresh() {
        secureInput = secureInputActive()
    }

    func start() async {
        guard !busy else { return }
        starting = true
        guard await micAllowed() else {
            starting = false
            return notify("Voice Studio can’t use the microphone. Allow it in System Settings › Privacy & Security › Microphone.")
        }
        guard starting else { return }  // the shortcut went up while macOS asked about the microphone
        starting = false
        do {
            try recorder.start()
        } catch {
            return notify("Voice Studio can’t find a microphone.")
        }
        kept = nil
        noticeEnds?.cancel()
        state = .recording
        autoStop = Task { [weak self, clock = self.clock] in
            do { try await clock.sleep(for: .seconds(300)) } catch { return }
            await self?.stop()
        }
    }

    func stop() async {
        starting = false
        guard state == .recording else { return }
        autoStop?.cancel()
        let samples = recorder.stop()
        guard samples.count >= 4800 else {  // under 0.3 s: a slip of the key
            state = resting
            return
        }
        await send(WAV.encode(samples), typing: true)
    }

    func cancel() {
        starting = false
        guard state == .recording else { return }
        autoStop?.cancel()
        _ = recorder.stop()
        state = resting
    }

    private var busy: Bool { starting || state == .recording || state == .transcribing }

    private var resting: State { stopListening == nil ? .notSetUp : .idle }

    private func send(_ wav: Data, typing: Bool) async {
        guard let port = port() else {
            kept = wav
            return notify("Voice Studio’s engine isn’t running. Your recording is kept.")
        }
        state = .transcribing
        let text: String
        do {
            text = try await transcribe(wav, port, language).trimmingCharacters(in: .whitespacesAndNewlines)
        } catch {
            switch error {
            case .busy:
                kept = wav
                notify("Voice Studio is busy with a file. Your recording is kept: choose Transcribe Last Recording Again when it’s done.")
            case .engineDown:
                kept = wav
                notify("Voice Studio’s engine isn’t running. Your recording is kept.")
            case .timedOut:
                kept = wav
                notify("Voice Studio took too long to answer. Your recording is kept.")
            case .modelMissing(let message), .engine(_, let message):
                notify(message)
            }
            return
        }
        kept = nil
        guard let first = text.first else { return notify("No speech heard.") }
        guard typing else {
            await remember(text)
            lastText = text
            return notify("Transcribed. Use Copy Last Dictation.")
        }
        lastText = text
        // Not remembered: a field holding Secure Event Input may be a password
        guard !secureInputActive() else {
            return notify("That field doesn’t accept typing from other apps. Use Copy Last Dictation.")
        }
        let app = frontmostApp()
        let recent = lastTyped.map { $0.app == app && $0.elapsed() < .seconds(120) } ?? false
        let space = Spacing.needsSpace(before: characterBeforeCaret(), first: first, sameAppRecently: recent)
        await type(space ? " " + text : text)
        let elapsed = stopwatch(self.clock)
        lastTyped = app.map { ($0, elapsed) }
        await remember(text)
        state = resting
    }

    private func notify(_ message: String) {
        state = .notice(message)
        noticeEnds?.cancel()
        noticeEnds = Task { [weak self, clock = self.clock] in
            do { try await clock.sleep(for: .seconds(4)) } catch { return }
            guard let self, self.state == .notice(message) else { return }
            self.state = self.resting
        }
    }

    private func listen() {
        if state == .recording { cancel() }
        stopListening?()
        stopListening = preset == .off ? nil : startListening(preset) { [weak self] in self?.handle($0) }
        if state == .idle || state == .notSetUp { state = resting }
    }

    /// Every 2 s: Secure Event Input, a new Accessibility grant (start the shortcut), or a withdrawn one.
    private func watch() {
        Task { [weak self, clock = self.clock] in
            while true {
                do { try await clock.sleep(for: .seconds(2)) } catch { return }
                guard let self else { return }
                self.refresh()
                // Secure Event Input hides the shortcut's key-up from the tap: end the take, nothing gets typed
                if self.secureInput && self.state == .recording { await self.stop() }
                if self.stopListening == nil {
                    if self.preset != .off { self.listen() }
                } else if !self.accessibilityGranted() {
                    self.stopListening?()
                    self.stopListening = nil
                    if self.state == .idle { self.state = .notSetUp }
                }
            }
        }
    }
}
