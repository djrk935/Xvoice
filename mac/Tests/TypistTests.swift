import Foundation
import Testing
@testable import VoiceStudioKit

private let family = "👨‍👩‍👧‍👦"

@Test func asciiSplitsAtTwenty() {
    let text = String(repeating: "abcde", count: 9)
    #expect(Typist.chunks(text).map(\.utf16.count) == [20, 20, 5])
}

@Test func familyEmojiIsNeverSplit() {
    #expect(family.utf16.count == 11)
    let text = String(repeating: "a", count: 15) + family + "b"
    #expect(Typist.chunks(text) == [String(repeating: "a", count: 15), family + "b"])
    // A single grapheme longer than the limit goes out whole, on its own
    #expect(Typist.chunks("ab" + family + "c", maxUTF16: 5) == ["ab", family, "c"])
}

@Test func cjkSplitsAtTwenty() {
    let text = String(repeating: "你好世界語", count: 6)
    #expect(Typist.chunks(text).map(\.count) == [20, 10])
}

@Test func combiningAccentStaysWhole() {
    let accented = "e\u{301}"
    let text = String(repeating: "a", count: 19) + accented + "z"
    #expect(Typist.chunks(text) == [String(repeating: "a", count: 19), accented + "z"])
}

@Test func chunksJoinBackToTheInput() {
    let texts = ["", "Hello, world.", String(repeating: "Mixed 中文 and 👍🏽 emoji, café. ", count: 7), family + family]
    for text in texts {
        let chunks = Typist.chunks(text)
        #expect(chunks.joined() == text)
        #expect(chunks.allSatisfy { $0.utf16.count <= 20 && !$0.isEmpty })
    }
}
