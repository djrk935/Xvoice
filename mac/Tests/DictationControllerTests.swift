import Foundation
import Testing
@testable import VoiceStudioKit

private final class StubRecorder: Recording {
    var samples = [Int16](repeating: 300, count: 16000)
    var error: (any Error)?
    var starts = 0
    var stops = 0

    func start() throws {
        if let error { throw error }
        starts += 1
    }

    func stop() -> [Int16] {
        stops += 1
        return samples
    }
}

/// Sleeps until cancelled, so notices stay up and the 2 s check never runs during a test.
private struct StillClock: Clock {
    var now: ContinuousClock.Instant { .now }
    var minimumResolution: Duration { .zero }
    func sleep(until deadline: ContinuousClock.Instant, tolerance: Duration?) async throws {
        try await Task.sleep(for: .seconds(86_400))
    }
}

/// The controller's world, all stubs.
@MainActor private final class Rig {
    let recorder = StubRecorder()
    var reply: Result<String, DictateError> = .success("Hello")
    var sent: [(wav: Data, port: Int, language: String)] = []
    var typed: [String] = []
    var remembered: [String] = []
    var secure = false
    var before: Character?
    var frontmost: String? = "com.apple.TextEdit"
    var port: Int? = 8765
    var micAllowed = true
    var listening = true
    var listens: [HotkeyPreset] = []
    let suite = "VoiceStudioTests.\(UUID().uuidString)"
    lazy var defaults = UserDefaults(suiteName: suite)!

    func controller() -> DictationController {
        DictationController(
            recorder: recorder,
            transcribe: { wav, port, language throws(DictateError) in
                self.sent.append((wav, port, language))
                return try self.reply.get()
            },
            type: { self.typed.append($0) },
            secureInputActive: { self.secure },
            characterBeforeCaret: { self.before },
            frontmostApp: { self.frontmost },
            remember: { self.remembered.append($0) },
            port: { self.port },
            micAllowed: { self.micAllowed },
            accessibilityGranted: { self.listening },
            listen: { preset, _ in
                self.listens.append(preset)
                guard self.listening else { return nil }
                return {}
            },
            defaults: defaults,
            clock: StillClock())
    }

    func cleanUp() {
        defaults.removePersistentDomain(forName: suite)
    }
}

@MainActor private func take(_ dictation: DictationController) async {
    await dictation.start()
    #expect(dictation.state == .recording)
    await dictation.stop()
}

@MainActor @Suite struct DictationControllerTests {
    @Test func shortTakeSendsNothing() async {
        let rig = Rig()
        rig.recorder.samples = [Int16](repeating: 300, count: 4799)
        let dictation = rig.controller()
        await take(dictation)
        #expect(dictation.state == .idle)
        #expect(rig.sent.isEmpty && rig.typed.isEmpty && rig.remembered.isEmpty)
        #expect(!dictation.canRetry)
    }

    @Test func noPortKeepsTheTake() async {
        let rig = Rig()
        rig.port = nil
        let dictation = rig.controller()
        await take(dictation)
        #expect(dictation.state == .notice("Voice Studio’s engine isn’t running. Your recording is kept."))
        #expect(dictation.canRetry)
        #expect(rig.sent.isEmpty && rig.typed.isEmpty)

        rig.port = 8765
        await dictation.retry()
        #expect(rig.sent.map(\.wav) == [WAV.encode(rig.recorder.samples)])
        #expect(rig.remembered == ["Hello"])
        #expect(rig.typed.isEmpty)
        #expect(!dictation.canRetry)
    }

    @Test func emptyTextIsANotice() async {
        let rig = Rig()
        rig.reply = .success("  ")
        let dictation = rig.controller()
        await take(dictation)
        #expect(dictation.state == .notice("No speech heard."))
        #expect(rig.typed.isEmpty && rig.remembered.isEmpty)
        #expect(dictation.lastText == nil)
    }

    @Test func secureInputTypesNothing() async {
        let rig = Rig()
        rig.secure = true
        let dictation = rig.controller()
        await take(dictation)
        #expect(dictation.state == .notice("That field doesn’t accept typing from other apps. Use Copy Last Dictation."))
        #expect(rig.typed.isEmpty)
        #expect(rig.remembered.isEmpty)  // it may be a password
        #expect(dictation.lastText == "Hello")
    }

    @Test func successTypesOnceAndRemembersWithoutTheSpace() async {
        let rig = Rig()
        rig.before = "."
        let dictation = rig.controller()
        await take(dictation)
        #expect(rig.typed == [" Hello"])
        #expect(rig.remembered == ["Hello"])
        #expect(dictation.lastText == "Hello")
        #expect(dictation.state == .idle)
        #expect(rig.sent.count == 1)
        #expect(rig.sent.first?.port == 8765)
        #expect(rig.sent.first?.language == "auto")
        #expect(rig.sent.first?.wav == WAV.encode(rig.recorder.samples))

        // The caret can't be read: a second take into the same app soon after is still spaced
        rig.before = nil
        rig.reply = .success("World")
        await take(dictation)
        #expect(rig.typed == [" Hello", " World"])

        // Another app, caret unknown: no space
        rig.frontmost = "com.apple.Notes"
        rig.reply = .success("Again")
        await take(dictation)
        #expect(rig.typed == [" Hello", " World", "Again"])
        #expect(rig.remembered == ["Hello", "World", "Again"])
    }

    @Test func busyKeepsTheTakeForRetry() async {
        let rig = Rig()
        rig.reply = .failure(.busy)
        let dictation = rig.controller()
        await take(dictation)
        #expect(dictation.state == .notice(
            "Voice Studio is busy with a file. Your recording is kept: choose Transcribe Last Recording Again when it’s done."))
        #expect(dictation.canRetry)
        #expect(rig.typed.isEmpty && rig.remembered.isEmpty)

        rig.reply = .success("Hello")
        await dictation.retry()
        #expect(rig.sent.count == 2)
        #expect(rig.sent[1].wav == rig.sent[0].wav)
        #expect(rig.remembered == ["Hello"])
        #expect(rig.typed.isEmpty)  // focus has moved on
        #expect(dictation.lastText == "Hello")
        #expect(dictation.state == .notice("Transcribed. Use Copy Last Dictation."))
        #expect(!dictation.canRetry)
    }

    @Test func slowOrDownEngineKeepsTheTake() async {
        let rig = Rig()
        rig.reply = .failure(.timedOut)
        let dictation = rig.controller()
        await take(dictation)
        #expect(dictation.state == .notice("Voice Studio took too long to answer. Your recording is kept."))
        #expect(dictation.canRetry)

        rig.reply = .failure(.engineDown)
        await dictation.retry()
        #expect(dictation.state == .notice("Voice Studio’s engine isn’t running. Your recording is kept."))
        #expect(dictation.canRetry)

        // A new take drops the kept one
        rig.reply = .success("Hello")
        await take(dictation)
        #expect(!dictation.canRetry)
        #expect(rig.typed == ["Hello"])
    }

    @Test func engineErrorsShowTheEnginesWords() async {
        let rig = Rig()
        rig.reply = .failure(.modelMissing("Install a Whisper model in Models first."))
        let dictation = rig.controller()
        await take(dictation)
        #expect(dictation.state == .notice("Install a Whisper model in Models first."))
        #expect(!dictation.canRetry)

        rig.reply = .failure(.engine(code: "internal", message: "That recording wasn’t transcribed."))
        await take(dictation)
        #expect(dictation.state == .notice("That recording wasn’t transcribed."))
        #expect(rig.typed.isEmpty)
    }

    @Test func microphoneDeniedIsANotice() async {
        let rig = Rig()
        rig.micAllowed = false
        let dictation = rig.controller()
        await dictation.start()
        #expect(dictation.state == .notice(
            "Voice Studio can’t use the microphone. Allow it in System Settings › Privacy & Security › Microphone."))
        #expect(rig.recorder.starts == 0)
        await dictation.stop()
        #expect(rig.sent.isEmpty && rig.recorder.stops == 0)
    }

    @Test func noMicrophoneIsANotice() async {
        let rig = Rig()
        rig.recorder.error = RecorderError.noMicrophone
        let dictation = rig.controller()
        await dictation.start()
        #expect(dictation.state == .notice("Voice Studio can’t find a microphone."))
        await dictation.stop()
        #expect(rig.sent.isEmpty)
    }

    @Test func cancelDropsSamples() async {
        let rig = Rig()
        let dictation = rig.controller()
        await dictation.start()
        dictation.cancel()
        #expect(dictation.state == .idle)
        #expect(rig.recorder.stops == 1)
        await dictation.stop()
        #expect(rig.sent.isEmpty && rig.recorder.stops == 1)
    }

    @Test func notSetUpWithoutTheShortcut() async {
        let rig = Rig()
        defer { rig.cleanUp() }
        rig.listening = false
        let dictation = rig.controller()
        #expect(dictation.preset == .fnSpace)
        #expect(dictation.state == .notSetUp)
        #expect(rig.listens == [.fnSpace])

        rig.listening = true
        dictation.preset = .off
        #expect(dictation.state == .notSetUp)
        #expect(rig.listens == [.fnSpace])

        dictation.preset = .rightOption
        #expect(dictation.state == .idle)
        #expect(rig.listens == [.fnSpace, .rightOption])
        #expect(rig.defaults.string(forKey: "dictate.hotkey") == "rightOption")
        #expect(rig.controller().preset == .rightOption)
    }

    @Test func languageIsSentAndKept() async {
        let rig = Rig()
        defer { rig.cleanUp() }
        let dictation = rig.controller()
        #expect(dictation.language == "auto")
        dictation.language = "fr"
        await take(dictation)
        #expect(rig.sent.first?.language == "fr")
        #expect(rig.defaults.string(forKey: "dictate.language") == "fr")
    }
}
