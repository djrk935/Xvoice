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
    // ...and so does the call that hands the page a dictation made in another app
    let remember = try #require(WebStore.rememberDictationScript.firstMatch(of: /window\.(\w+)\?\.(\w+)\(text\)/))
    #expect(remember.1 == WebStore.messageHandler)
    #expect(js.contains("window.\(quit.1) = Object.freeze({ \(remember.2), \(quit.2) })"))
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
/// answers when the test calls the next of `answer` (true, or the code it fails with). `stored` is the page's
/// localStorage as it loads. The page last read lines 1-4 as "line n" and speaker 1 as "Speaker 1"; dub.lines and
/// dub.get answer the same, but for what `elsewhere` ("n" or "speaker k": text) says another window saved since.
private func dubSaves(stored: [String: String] = [:], elsewhere: [String: String] = [:]) throws -> JSContext {
    let js = try pageFile("app.js")
    let from = try #require(js.range(of: "function duFlush(")).lowerBound
    let to = try #require(js.range(of: "async function duEdit(")).lowerBound
    let page = try #require(JSContext())
    page.setObject(stored, forKeyedSubscript: "stored" as NSString)
    page.setObject(elsewhere, forKeyedSubscript: "elsewhere" as NSString)
    page.evaluateScript("""
        let duId = 'dub', duSaveTimer = null, duSaving = Promise.resolve(true);
        let duLines = [1, 2, 3, 4].map((n) => ({ n, translation: `line ${n}` })), duData = { speakers: [{ id: 1, name: 'Speaker 1' }] };
        const now = { lines: duLines.map((l) => ({ ...l, translation: elsewhere[l.n] ?? l.translation })),
          speakers: duData.speakers.map((s) => ({ ...s, name: elsewhere[`speaker ${s.id}`] ?? s.name })) };
        const duPending = { lines: new Map(), names: new Map() }, sent = [], answer = [];
        const clearTimeout = () => {}, addEventListener = () => {};
        const items = new Map(Object.entries(stored)), localStorage = {
          get length() { return items.size; }, key: (i) => [...items.keys()][i] ?? null, getItem: (k) => items.get(k) ?? null,
          setItem: (k, v) => { items.set(k, String(v)); }, removeItem: (k) => { items.delete(k); },
        };
        class TextEncoder { encode(s) { return { length: unescape(encodeURIComponent(s)).length }; } }
        const duEdit = (id, lines, speakers, keepalive) => {
          sent.push(lines.map((l) => l.translation).join() + (keepalive ? ' kept alive' : ''));
          return new Promise((done) => answer.push(done));
        };
        const rpc = (method, { id, lines = [], speakers }) => {
          if (method === 'dub.lines') return Promise.resolve(now.lines);
          if (method === 'dub.get') return Promise.resolve({ ...duData, speakers: now.speakers });
          sent.push(`${method} ${id}: ${lines.map((l) => l.translation).join()}${speakers ? ` / ${speakers.map((s) => `${s.id}=${s.name}`)}` : ''}`);
          return new Promise((done, fail) => answer.push((ok) => (ok === true ? done({}) : fail({ code: ok }))));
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

private let waiting = "voicestudio.dub.unsaved.dub"

/// Leaving, a save too big to keep alive goes to localStorage instead, merged with an older one for the same dub, each
/// line with the text the page last read for it.
@Test func bigLeavingSaveWaitsInStorage() throws {
    let page = try dubSaves()
    // 30,001 characters but 60,002 bytes in UTF-8, over the 60,000 a kept-alive save may carry
    page.evaluateScript("duPending.lines.set(1, 'é'.repeat(30001)); duPending.lines.set(2, 'two'); duFlush(true);")
    page.evaluateScript("duPending.lines.set(1, 'ü'.repeat(30001)); duPending.lines.set(3, 'three'); duFlush(true);")
    #expect(page.evaluateScript("sent.length")?.toInt32() == 0)
    let lines = "Object.entries(JSON.parse(localStorage.getItem('\(waiting)')).lines).map(([n, [t, was]]) => `${n}${t.slice(0, 3)}<${was}`).join()"
    #expect(page.evaluateScript(lines)?.toString() == "1üüü<line 1,2two<line 2,3thr<line 3")
}

/// The next load sends what waits as one dub.edit, and clears it once it lands.
@Test func waitingSaveIsSentOnTheNextLoad() throws {
    let page = try dubSaves(stored: [waiting: #"{"lines":{"4":["waited","line 4"]},"names":{"1":["Ana","Speaker 1"]}}"#])
    #expect(page.evaluateScript("sent.join(' | ')")?.toString() == "dub.edit dub: waited / 1=Ana")
    page.evaluateScript("answer.shift()?.(true)")
    #expect(page.evaluateScript("localStorage.length")?.toInt32() == 0)
}

/// What waits never puts older text over a save made since anywhere else (another window or browser, Dub into another
/// language): a line or name whose text changed after the page last read it is left as it is; the rest is sent.
@Test func waitingSaveLeavesWhatChangedSince() throws {
    let stored = [waiting: #"{"lines":{"1":["mine one","line 1"],"2":["mine two","line 2"]},"names":{"1":["Ana","Speaker 1"]}}"#]
    let page = try dubSaves(stored: stored, elsewhere: ["1": "newer one", "speaker 1": "Bea"])
    #expect(page.evaluateScript("sent.join(' | ')")?.toString() == "dub.edit dub: mine two")
    page.evaluateScript("answer.shift()?.(true)")
    #expect(page.evaluateScript("localStorage.length")?.toInt32() == 0)
    let retargeted = try dubSaves(stored: stored, elsewhere: ["1": "Bonjour un", "2": "Bonjour deux", "speaker 1": "Bea"])
    #expect(retargeted.evaluateScript("sent.length")?.toInt32() == 0)
    #expect(retargeted.evaluateScript("localStorage.length")?.toInt32() == 0)
}

/// What waits stays for the next load when its save fails, unless the dub is gone.
@Test func waitingSaveStaysUntilItLands() throws {
    for (code, stays) in [("offline", 1), ("busy", 1), ("not_found", 0)] {
        let page = try dubSaves(stored: [waiting: #"{"lines":{"4":["waited","line 4"]},"names":{}}"#])
        page.evaluateScript("answer.shift()?.('\(code)')")
        #expect(page.evaluateScript("localStorage.length")?.toInt32() == Int32(stays), "\(code)")
    }
}

/// A leaving save that fits is still sent at once, kept alive.
@Test func smallLeavingSaveIsKeptAlive() throws {
    let page = try dubSaves()
    page.evaluateScript("duPending.lines.set(1, 'small'); duFlush(true);")
    #expect(page.evaluateScript("sent.join(' | ')")?.toString() == "small kept alive")
    #expect(page.evaluateScript("localStorage.length")?.toInt32() == 0)
}

/// What waits never puts back text older than a save made after it: it goes first, and a newer save of a line
/// takes that line out of it.
@Test func waitingSaveNeverUndoesANewerOne() throws {
    let page = try dubSaves(stored: [waiting: #"{"lines":{"1":["old one","line 1"],"2":["old two","line 2"]},"names":{}}"#])
    page.evaluateScript("duPending.lines.set(1, 'new one'); duFlush();")
    #expect(page.evaluateScript("sent.join(' | ')")?.toString() == "dub.edit dub: old one,old two")
    page.evaluateScript("answer.shift()?.('offline')")
    #expect(page.evaluateScript("sent.join(' | ')")?.toString() == "dub.edit dub: old one,old two | new one")
    #expect(page.evaluateScript("localStorage.getItem('\(waiting)')")?.toString() == #"{"lines":{"2":["old two","line 2"]},"names":{}}"#)
}

/// Sizes in decimal units, as Finder counts, rounded up: never "1000 KB" or "1000.0 MB", and a file over a limit is
/// never shown at it ("4.0 GB" beside "That file is over 4 GB").
@Test func sizesRoundUpIntoTheNextUnit() throws {
    let js = try pageFile("app.js")
    let line = try #require(js.split(separator: "\n").first(where: { $0.hasPrefix("const bytes =") }))
    let page = try #require(JSContext())
    page.evaluateScript(String(line))
    for (n, shown) in [(1, "1 KB"), (999_000, "999 KB"), (999_001, "1.0 MB"), (999_999, "1.0 MB"), (500_000_000, "500.0 MB"),
                       (500_000_001, "500.1 MB"), (999_900_000, "999.9 MB"), (999_900_001, "1.0 GB"), (999_999_999, "1.0 GB"),
                       (4_000_000_000, "4.0 GB"), (4_000_000_001, "4.1 GB")] {
        #expect(page.evaluateScript("bytes(\(n))")?.toString() == shown, "\(n)")
    }
}
