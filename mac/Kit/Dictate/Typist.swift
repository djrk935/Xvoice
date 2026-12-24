import Carbon.HIToolbox
import CoreGraphics

/// Types dictated text at the cursor as Unicode key events, so the clipboard never sees it.
enum Typist {
    /// Marks our own key events, so our shortcut tap lets them through untouched.
    static let marker: Int64 = 0x5653_4454  // "VSDT"

    /// Whole characters only, at most `maxUTF16` units each (a key event carries up to 20);
    /// a single character longer than that goes out on its own.
    static func chunks(_ text: String, maxUTF16: Int = 20) -> [String] {
        var chunks: [String] = []
        var current = ""
        var units = 0
        for character in text {
            let count = character.utf16.count
            if units > 0 && units + count > maxUTF16 {
                chunks.append(current)
                current = ""
                units = 0
            }
            current.append(character)
            units += count
        }
        if units > 0 { chunks.append(current) }
        return chunks
    }

    /// Off the main thread, so our own tap on the main run loop can pass the events while they are posted.
    static func type(_ text: String) async {
        await Task.detached {
            let source = CGEventSource(stateID: .hidSystemState)
            for chunk in chunks(text) {
                let units = Array(chunk.utf16)
                for down in [true, false] {
                    guard let event = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: down) else { continue }
                    event.flags = []  // a modifier still held must not turn the text into shortcuts
                    event.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units)
                    event.setIntegerValueField(.eventSourceUserData, value: marker)
                    event.post(tap: .cghidEventTap)
                    try? await Task.sleep(for: .milliseconds(1))
                }
            }
        }.value
    }

    /// True while any process (a password field, Terminal's Secure Keyboard Entry) holds Secure Event Input:
    /// then no tap sees keys, and typed text may land nowhere.
    static var secureInputActive: Bool { IsSecureEventInputEnabled() }
}
