import Testing
@testable import VoiceStudioKit

@Test func statusCopyIsVerbatim() {
    let starting = EngineStatusView.copy(.starting)
    #expect(starting.title == "Starting Voice Studio…")
    #expect(starting.message == "The first start after an update can take a minute.")

    let notSetUp = EngineStatusView.copy(.failed(.notSetUp(path: "/Users/x/Xvoice/engine")))
    #expect(notSetUp.title == "Voice Studio’s engine isn’t set up.")
    #expect(notSetUp.message == "Run uv sync in /Users/x/Xvoice/engine, then choose Try Again.")

    let port = EngineStatusView.copy(.failed(.portTaken(port: 18765)))
    #expect(port.title == "Another program is using port 18765.")  // no digit grouping
    #expect(port.message == "Quit it, or choose another port in Settings, then choose Try Again.")

    let other = EngineStatusView.copy(.failed(.otherEngine))
    #expect(other.title == "Voice Studio is already running on another port.")
    #expect(other.message == "Quit it, or set its port in Settings, then choose Try Again.")

    let exited = EngineStatusView.copy(.failed(.exited(code: 1, log: "Traceback\nboom")))
    #expect(exited.title == "The engine stopped.")
    #expect(exited.log == "Traceback\nboom")
    #expect(EngineStatusView.copy(.failed(.timedOut(log: ""))).title == "The engine didn’t start in time.")
    #expect(EngineStatusView.copy(.failed(.timedOut(log: ""))).log == nil)
    #expect(EngineStatusView.copy(.failed(.lost)).title == "The engine stopped answering.")
}
