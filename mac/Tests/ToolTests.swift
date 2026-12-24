import AppKit
import Foundation
import Testing
@testable import VoiceStudioKit

@Test func toolsMatchThePageNav() throws {
    let page = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .appending(path: "engine/voicestudio_engine/web/index.html")
    let html = try String(contentsOf: page, encoding: .utf8)
    let links = html.matches(of: /data-route="([^"]+)">([^<]+)</).map {
        (String($0.1), String($0.2).replacingOccurrences(of: "&amp;", with: "&"))
    }
    #expect(links.map(\.0) == Tool.allCases.map(\.rawValue))
    #expect(links.map(\.1) == Tool.allCases.map(\.title))
}

@Test func symbolsExist() {
    for tool in Tool.allCases {
        #expect(NSImage(systemSymbolName: tool.symbol, accessibilityDescription: nil) != nil, "\(tool.symbol)")
    }
}

@Test func routesParse() {
    #expect(Tool.from(route: "dub/3f2a9c1e-0b7d-4e55-9a51-6f0c2d8e7b14") == .dub)
    #expect(Tool.from(route: "dub") == .dub)
    #expect(Tool.from(route: "models") == .models)
    #expect(Tool.from(route: "") == nil)
    #expect(Tool.from(route: "nope") == nil)
    #expect(Tool.dub.hash == "#/dub")
    #expect(Tool.main == Array(Tool.allCases.dropLast()))
}
