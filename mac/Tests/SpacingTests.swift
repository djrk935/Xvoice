import Testing
@testable import VoiceStudioKit

@Test func secondTakeIsSpaced() {
    #expect(Spacing.needsSpace(before: ".", first: "H", sameAppRecently: false))
    #expect(Spacing.needsSpace(before: "d", first: "a", sameAppRecently: false))
}

@Test func noSpaceAtStartOrAfterSpace() {
    #expect(!Spacing.needsSpace(before: nil, first: "H", sameAppRecently: false))
    #expect(!Spacing.needsSpace(before: " ", first: "H", sameAppRecently: true))
    #expect(!Spacing.needsSpace(before: "\n", first: "H", sameAppRecently: true))
    #expect(!Spacing.needsSpace(before: "(", first: "H", sameAppRecently: true))
    #expect(!Spacing.needsSpace(before: "“", first: "H", sameAppRecently: true))
}

@Test func noSpaceForChinese() {
    #expect(!Spacing.needsSpace(before: "。", first: "你", sameAppRecently: true))
    #expect(!Spacing.needsSpace(before: "好", first: "H", sameAppRecently: false))
    #expect(!Spacing.needsSpace(before: ".", first: "こ", sameAppRecently: false))
    #expect(!Spacing.needsSpace(before: "。", first: "H", sameAppRecently: false))
}

@Test func koreanIsSpaced() {
    #expect(Spacing.needsSpace(before: ".", first: "반", sameAppRecently: false))
}

@Test func unknownCaretUsesRecentApp() {
    #expect(Spacing.needsSpace(before: nil, first: "H", sameAppRecently: true))
    #expect(!Spacing.needsSpace(before: nil, first: "你", sameAppRecently: true))
}
