import Foundation
import Testing
@testable import VoiceStudioKit

private func pageFile(_ name: String) throws -> String {
    let web = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .appending(path: "engine/voicestudio_engine/web")
    return try String(contentsOf: web.appending(path: name), encoding: .utf8)
}

/// The names and sentences native code relies on are still in the page.
@Test func pageSpeaksTheBridge() throws {
    let js = try pageFile("app.js")
    let css = try pageFile("style.css")
    #expect(js.contains("window.webkit?.messageHandlers?.\(WebStore.messageHandler)?.postMessage({ route: r })"))
    #expect(js.contains("window.\(WebStore.messageHandler) = Object.freeze({ rememberDictation })"))
    #expect(js.contains("document.documentElement.classList.contains('native')"))
    #expect(js.contains("Voice Studio can’t use the microphone. Allow it in System Settings › Privacy & Security › Microphone, then try again."))
    #expect(WebStore.nativeClassScript.contains("classList.add('native')"))

    let rule = try #require(css.range(of: "html.native .sidebar { display: none; }"))
    #expect(css.contains("html.native body { grid-template-columns: minmax(0, 1fr);"))
    // Last, after every narrow-window rule, so none of them can bring the page's sidebar back
    let narrow = try #require(css.range(of: "@media (max-width", options: .backwards))
    #expect(rule.lowerBound > narrow.lowerBound)
}
