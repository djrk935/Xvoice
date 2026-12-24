import Foundation
import Testing
@testable import VoiceStudioKit

@Test func navigationPolicy() {
    let cases: [(String, Bool, NavigationDecision)] = [
        ("http://127.0.0.1:8765/", false, .allow),
        ("http://localhost:8765/static/app.js", false, .allow),
        ("http://127.0.0.1:8765/#/dub/3f2a9c1e", false, .allow),
        ("http://127.0.0.1:9000/", true, .block),
        ("http://localhost:9000/", false, .block),
        ("https://127.0.0.1:8765/", true, .block),
        ("https://example.com/", true, .openInBrowser),
        ("https://example.com/", false, .block),
        ("http://example.com:8765/", true, .openInBrowser),
        ("mailto:someone@example.com", true, .openInBrowser),
        ("mailto:someone@example.com", false, .block),
        ("file:///Users/x/a.mp4", true, .block),
        ("file:///Users/x/a.mp4", false, .block),
        ("blob:http://127.0.0.1:8765/1b2c3d4e", false, .allow),
        ("blob:http://127.0.0.1:9000/1b2c3d4e", false, .block),
        ("blob:https://example.com/1b2c3d4e", true, .block),
        ("about:blank", false, .allow),
        ("about:srcdoc", false, .block),
        ("javascript:alert(1)", true, .block),
        ("data:text/html,hi", true, .block),
    ]
    for (url, activated, expected) in cases {
        #expect(WebPolicy.navigation(URL(string: url)!, port: 8765, userActivated: activated) == expected,
                "\(url) activated: \(activated)")
    }
}

@Test func downloadDecisions() {
    #expect(WebPolicy.download(mimeCanShow: true, contentDisposition: "attachment; filename=\"dub.mp4\""))
    #expect(WebPolicy.download(mimeCanShow: true, contentDisposition: "Attachment"))
    #expect(!WebPolicy.download(mimeCanShow: true, contentDisposition: "inline"))
    #expect(!WebPolicy.download(mimeCanShow: true, contentDisposition: nil))
    #expect(WebPolicy.download(mimeCanShow: false, contentDisposition: nil))
    #expect(WebPolicy.download(mimeCanShow: false, contentDisposition: "inline"))
}

@Test func suggestedNamesAreSafe() {
    #expect(WebPolicy.safeFileName("../etc/x.wav") == "etcx.wav")
    #expect(WebPolicy.safeFileName("a:b.srt") == "ab.srt")
    #expect(WebPolicy.safeFileName(".hidden") == "hidden")
    #expect(WebPolicy.safeFileName("") == "Voice Studio export")
    #expect(WebPolicy.safeFileName("/..") == "Voice Studio export")
    #expect(WebPolicy.safeFileName("a\u{0}b\nc\u{7f}.txt") == "abc.txt")
    #expect(WebPolicy.safeFileName("Café talk (dub).mp4") == "Café talk (dub).mp4")

    let long = WebPolicy.safeFileName(String(repeating: "a", count: 296) + ".mp4")  // 300 bytes
    #expect(long.utf8.count == 255)
    #expect(long.hasSuffix(".mp4"))
    let wide = WebPolicy.safeFileName(String(repeating: "é", count: 150) + ".mp4")  // two bytes a letter
    #expect(wide.utf8.count <= 255)
    #expect(wide.hasSuffix(".mp4"))
    #expect(wide.dropLast(4).allSatisfy { $0 == "é" })
}

@Test func microphoneOnlyForUs() {
    #expect(WebPolicy.allowsMicrophone(host: "127.0.0.1", port: 8765, ours: 8765))
    #expect(WebPolicy.allowsMicrophone(host: "localhost", port: 8765, ours: 8765))
    #expect(!WebPolicy.allowsMicrophone(host: "127.0.0.1", port: 9000, ours: 8765))
    #expect(!WebPolicy.allowsMicrophone(host: "localhost", port: 0, ours: 8765))
    #expect(!WebPolicy.allowsMicrophone(host: "example.com", port: 8765, ours: 8765))
}

@Test func routeMessages() {
    #expect(WebPolicy.route(NSDictionary(dictionary: ["route": "dub"])) == .dub)
    #expect(WebPolicy.route(["route": "models"] as [String: Any]) == .models)
    #expect(WebPolicy.route(NSDictionary(dictionary: ["route": 42])) == nil)
    #expect(WebPolicy.route(NSDictionary()) == nil)
    #expect(WebPolicy.route(NSDictionary(dictionary: ["route": "nope"])) == nil)
    #expect(WebPolicy.route("dub") == nil)
}
