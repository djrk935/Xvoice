import Foundation
import JavaScriptCore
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
    // Quit's call names the bridge and a function on it: a rename on one side alone would silently skip the save
    let quit = try #require(WebStore.beforeQuitScript.firstMatch(of: /window\.(\w+)\?\.(\w+)\?\.\(\)/))
    #expect(quit.1 == WebStore.messageHandler)
    #expect(js.contains("window.\(quit.1) = Object.freeze({ rememberDictation, \(quit.2) })"))
    #expect(js.contains("document.documentElement.classList.contains('native')"))
    #expect(js.contains("Voice Studio can’t use the microphone. Allow it in System Settings › Privacy & Security › Microphone, then try again."))
    #expect(WebStore.nativeClassScript.contains("classList.add('native')"))

    let rule = try #require(css.range(of: "html.native .sidebar { display: none; }"))
    #expect(css.contains("html.native body { grid-template-columns: minmax(0, 1fr);"))
    // Last, after every narrow-window rule, so none of them can bring the page's sidebar back
    let narrow = try #require(css.range(of: "@media (max-width", options: .backwards))
    #expect(rule.lowerBound > narrow.lowerBound)
}

/// The page's dub saves, from duFlush to beforeQuit, with dub.edit replaced: each call is noted in `sent`, and
/// answers when the test calls the next of `answer`.
private func dubSaves() throws -> JSContext {
    let js = try pageFile("app.js")
    let from = try #require(js.range(of: "function duFlush(")).lowerBound
    let to = try #require(js.range(of: "async function duEdit(")).lowerBound
    let page = try #require(JSContext())
    page.evaluateScript("""
        let duId = 'dub', duSaveTimer = null, duSaving = Promise.resolve(true);
        const duPending = { lines: new Map(), names: new Map() }, sent = [], answer = [];
        const clearTimeout = () => {}, addEventListener = () => {};
        const duEdit = (id, lines, speakers, keepalive) => {
          sent.push(lines.map((l) => l.translation).join() + (keepalive ? ' kept alive' : ''));
          return new Promise((done) => answer.push(done));
        };
        """)
    page.evaluateScript(String(js[from..<to]))
    try #require(page.exception == nil)
    return page
}

/// Quit's save goes after the saves on their way: sent at once, it could land before an older one that then undoes it.
@Test func quitSavesAfterTheSavesOnTheirWay() throws {
    let page = try dubSaves()
    page.evaluateScript("duPending.lines.set(2, 'A'); duFlush();")  // on its way
    page.evaluateScript("duPending.lines.set(2, 'B'); duFlush();")  // queued behind it, as the 800 ms save queues
    page.evaluateScript("let quit = 'waiting';")
    page.evaluateScript("duPending.lines.set(2, 'C'); beforeQuit().then(() => { quit = 'saved'; });")
    #expect(page.evaluateScript("sent.join(' | ')")?.toString() == "A")
    for _ in 0..<2 { page.evaluateScript("answer.shift()?.(true)") }
    #expect(page.evaluateScript("quit")?.toString() == "waiting")  // until its own save answers
    page.evaluateScript("answer.shift()?.(true)")
    #expect(page.evaluateScript("sent.join(' | ')")?.toString() == "A | B | C")
    #expect(page.evaluateScript("quit")?.toString() == "saved")
}

/// The page stays open while Quit waits, so its save isn't kept alive: WebKit refuses a kept-alive body over 64 KB.
@Test func quitSaveIsNotKeptAlive() throws {
    let page = try dubSaves()
    page.evaluateScript("duPending.lines.set(1, 'typed'); beforeQuit(); answer.shift()?.(true);")
    #expect(page.evaluateScript("sent.join(' | ')")?.toString() == "typed")
}
