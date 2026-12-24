import CoreGraphics
import Testing
@testable import VoiceStudioKit

private let space: Int64 = 49
private let fnKey: Int64 = 63
private let rightOption: Int64 = 61
private let letterA: Int64 = 0
/// Right Option down, as a keyboard reports it: the Option flag and the right key's own bit.
private let rightOptionDown = CGEventFlags(rawValue: CGEventFlags.maskAlternate.rawValue | HotkeyMachine.rightOptionDown)

@Test func fnSpaceStartsAndStopsSwallowed() {
    var machine = HotkeyMachine(preset: .fnSpace)
    #expect(machine.handle(.flagsChanged(code: fnKey, flags: .maskSecondaryFn)) == (.none, false))
    #expect(machine.handle(.keyDown(code: space, flags: .maskSecondaryFn, isRepeat: false)) == (.start, true))
    #expect(machine.handle(.keyUp(code: space, flags: .maskSecondaryFn)) == (.stop, true))
    #expect(machine.handle(.flagsChanged(code: fnKey, flags: [])) == (.none, false))
}

@Test func repeatsAreSwallowed() {
    var machine = HotkeyMachine(preset: .fnSpace)
    #expect(machine.handle(.keyDown(code: space, flags: .maskSecondaryFn, isRepeat: false)) == (.start, true))
    #expect(machine.handle(.keyDown(code: space, flags: .maskSecondaryFn, isRepeat: true)) == (.none, true))
    #expect(machine.handle(.keyDown(code: space, flags: .maskSecondaryFn, isRepeat: true)) == (.none, true))
    #expect(machine.handle(.keyUp(code: space, flags: .maskSecondaryFn)) == (.stop, true))
}

@Test func releasingFnFirstStops() {
    var machine = HotkeyMachine(preset: .fnSpace)
    #expect(machine.handle(.keyDown(code: space, flags: .maskSecondaryFn, isRepeat: false)) == (.start, true))
    #expect(machine.handle(.flagsChanged(code: fnKey, flags: [])) == (.stop, false))
    // Space comes up after the take ended: it belongs to the app again
    #expect(machine.handle(.keyUp(code: space, flags: [])) == (.none, false))
}

@Test func anotherKeyCancels() {
    var machine = HotkeyMachine(preset: .fnSpace)
    #expect(machine.handle(.keyDown(code: space, flags: .maskSecondaryFn, isRepeat: false)) == (.start, true))
    #expect(machine.handle(.keyDown(code: letterA, flags: .maskSecondaryFn, isRepeat: false)) == (.cancel, false))
    #expect(machine.handle(.keyUp(code: space, flags: .maskSecondaryFn)) == (.none, false))
}

@Test func spaceWithoutFnPassesThrough() {
    var machine = HotkeyMachine(preset: .fnSpace)
    #expect(machine.handle(.keyDown(code: space, flags: [], isRepeat: false)) == (.none, false))
    #expect(machine.handle(.keyUp(code: space, flags: [])) == (.none, false))
    // Fn + Space with Command is someone else's shortcut
    #expect(machine.handle(.keyDown(code: space, flags: [.maskSecondaryFn, .maskCommand], isRepeat: false))
        == (.none, false))
}

@Test func rightOptionPressAndRelease() {
    var machine = HotkeyMachine(preset: .rightOption)
    #expect(machine.handle(.flagsChanged(code: rightOption, flags: rightOptionDown)) == (.start, false))
    #expect(machine.handle(.flagsChanged(code: rightOption, flags: [])) == (.stop, false))
    // Left Option (58) is not the shortcut
    #expect(machine.handle(.flagsChanged(code: 58, flags: .maskAlternate)) == (.none, false))
    #expect(machine.handle(.keyDown(code: space, flags: .maskSecondaryFn, isRepeat: false)) == (.none, false))
    // Released while left Option is still held: the Option flag stays, the right key's bit goes
    #expect(machine.handle(.flagsChanged(code: rightOption, flags: rightOptionDown)) == (.start, false))
    #expect(machine.handle(.flagsChanged(code: rightOption, flags: .maskAlternate)) == (.stop, false))
}

@Test func rightOptionWithALetterCancels() {
    var machine = HotkeyMachine(preset: .rightOption)
    #expect(machine.handle(.flagsChanged(code: rightOption, flags: rightOptionDown)) == (.start, false))
    #expect(machine.handle(.keyDown(code: letterA, flags: rightOptionDown, isRepeat: false)) == (.cancel, false))
    #expect(machine.handle(.keyUp(code: letterA, flags: rightOptionDown)) == (.none, false))
    #expect(machine.handle(.flagsChanged(code: rightOption, flags: [])) == (.none, false))
}

@Test func aMissedKeyUpHealsOnTheNextPress() {
    var fn = HotkeyMachine(preset: .fnSpace)
    #expect(fn.handle(.keyDown(code: space, flags: .maskSecondaryFn, isRepeat: false)) == (.start, true))
    // Secure Event Input hid the key-up; the next press starts a take again
    #expect(fn.handle(.keyDown(code: space, flags: .maskSecondaryFn, isRepeat: false)) == (.start, true))
    #expect(fn.handle(.keyUp(code: space, flags: .maskSecondaryFn)) == (.stop, true))

    var option = HotkeyMachine(preset: .rightOption)
    #expect(option.handle(.flagsChanged(code: rightOption, flags: rightOptionDown)) == (.start, false))
    #expect(option.handle(.flagsChanged(code: rightOption, flags: rightOptionDown)) == (.start, false))
    #expect(option.handle(.flagsChanged(code: rightOption, flags: [])) == (.stop, false))
}

@Test func offIgnoresEverything() {
    var machine = HotkeyMachine(preset: .off)
    let inputs: [KeyInput] = [
        .keyDown(code: space, flags: .maskSecondaryFn, isRepeat: false), .keyUp(code: space, flags: .maskSecondaryFn),
        .flagsChanged(code: rightOption, flags: rightOptionDown), .flagsChanged(code: rightOption, flags: []),
    ]
    for input in inputs { #expect(machine.handle(input) == (.none, false)) }
}

@Test func presetTitles() {
    #expect(HotkeyPreset.allCases.map(\.title) == ["Hold Fn + Space", "Hold Right Option", "Off"])
}
