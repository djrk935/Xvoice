import CoreGraphics

/// The Dictate shortcut: presets rather than a key recorder.
public enum HotkeyPreset: String, CaseIterable, Identifiable, Sendable {
    case fnSpace, rightOption, off

    static let defaultsKey = "dictate.hotkey"

    public var id: Self { self }

    public var title: String {
        switch self {
        case .fnSpace: "Hold Fn + Space"
        case .rightOption: "Hold Right Option"
        case .off: "Off"
        }
    }
}

enum KeyInput: Sendable {
    case keyDown(code: Int64, flags: CGEventFlags, isRepeat: Bool), keyUp(code: Int64, flags: CGEventFlags),
         flagsChanged(code: Int64, flags: CGEventFlags)
}

public enum HotkeyAction: Equatable, Sendable { case none, start, stop, cancel }

/// Turns key events into take actions, and says which events to keep from the frontmost app.
struct HotkeyMachine: Sendable {
    let preset: HotkeyPreset
    private var active = false

    private static let space: Int64 = 49
    private static let rightOption: Int64 = 61
    static let rightOptionDown: UInt64 = 0x40  // NX_DEVICERALTKEYMASK

    init(preset: HotkeyPreset) {
        self.preset = preset
    }

    mutating func handle(_ input: KeyInput) -> (action: HotkeyAction, swallow: Bool) {
        switch preset {
        case .off: return (.none, false)
        case .fnSpace: return fnSpace(input)
        case .rightOption: return rightOption(input)
        }
    }

    private mutating func fnSpace(_ input: KeyInput) -> (action: HotkeyAction, swallow: Bool) {
        switch input {
        case .keyDown(Self.space, _, true):
            return (.none, active)
        case .keyDown(Self.space, let flags, false):
            // With Command, Control or Option held it's another app's shortcut
            guard flags.contains(.maskSecondaryFn), flags.isDisjoint(with: [.maskCommand, .maskControl, .maskAlternate]) else {
                return keyDown()
            }
            // A fresh press starts again even when a key-up was missed (Secure Event Input hides keys from taps)
            active = true
            return (.start, true)
        case .keyDown:
            return keyDown()
        case .keyUp(Self.space, _) where active:
            active = false
            return (.stop, true)
        case .flagsChanged(_, let flags) where active && !flags.contains(.maskSecondaryFn):
            active = false
            return (.stop, false)
        default:
            return (.none, false)
        }
    }

    private mutating func rightOption(_ input: KeyInput) -> (action: HotkeyAction, swallow: Bool) {
        switch input {
        case .flagsChanged(Self.rightOption, let flags):
            // The right Option key's own bit, so a held left Option can't hide its release
            let down = flags.rawValue & Self.rightOptionDown != 0
            defer { active = down }
            return (down ? .start : active ? .stop : .none, false)
        case .keyDown:
            // They are typing an Option character
            return keyDown()
        default:
            return (.none, false)
        }
    }

    /// Any other key going down during a take cancels it; the key reaches the app.
    private mutating func keyDown() -> (action: HotkeyAction, swallow: Bool) {
        defer { active = false }
        return (active ? .cancel : .none, false)
    }
}
