import ApplicationServices

/// Does a take need a space in front, as the page joins takes in its own text box.
enum Spacing {
    static func needsSpace(before: Character?, first: Character, sameAppRecently: Bool) -> Bool {
        guard let before else { return sameAppRecently && !isUnspaced(first) }
        return !(before.isWhitespace || openers.contains(before) || isUnspaced(before) || isUnspaced(first))
    }

    private static let openers: Set<Character> = ["(", "[", "{", "\"", "“", "‘", "«", "‹", "¿", "¡",
                                                  "（", "［", "｛", "「", "『", "【", "〈", "《", "〔"]

    /// Han, kana and CJK punctuation: Chinese and Japanese put no spaces between words or sentences.
    /// Hangul isn't here: Korean spaces its words.
    private static func isUnspaced(_ character: Character) -> Bool {
        guard let scalar = character.unicodeScalars.first?.value else { return false }
        switch scalar {
        case 0x2E80...0x2FDF,  // CJK radicals
             0x3000...0x30FF,  // CJK symbols and punctuation, hiragana, katakana
             0x31F0...0x31FF,  // katakana extensions
             0x3400...0x4DBF,  // Han extension A
             0x4E00...0x9FFF,  // Han
             0xF900...0xFAFF,  // Han compatibility
             0xFF00...0xFFEF,  // full-width forms, half-width katakana
             0x20000...0x3FFFF:  // Han extensions B onward
            return true
        default:
            return false
        }
    }

    /// The character just before the caret in the focused text, through Accessibility; nil whenever it can't say.
    static func characterBeforeCaret() -> Character? {
        let system = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(system, 0.25)  // an app that doesn't answer must not hold up typing
        guard let focused = copy(system, "AXFocusedUIElement"), CFGetTypeID(focused) == AXUIElementGetTypeID() else {
            return nil
        }
        let element = unsafeDowncast(focused, to: AXUIElement.self)
        guard let selection = copy(element, "AXSelectedTextRange"), CFGetTypeID(selection) == AXValueGetTypeID() else {
            return nil
        }
        var range = CFRange()
        guard AXValueGetValue(unsafeDowncast(selection, to: AXValue.self), .cfRange, &range), range.location > 0 else {
            return nil
        }
        // Two UTF-16 units, so a character outside the BMP comes back whole
        var before = CFRange(location: max(range.location - 2, 0), length: min(range.location, 2))
        guard let query = AXValueCreate(.cfRange, &before) else { return nil }
        var text: CFTypeRef?
        guard AXUIElementCopyParameterizedAttributeValue(element, "AXStringForRange" as CFString, query, &text)
                == .success else { return nil }
        return (text as? String)?.last
    }

    private static func copy(_ element: AXUIElement, _ attribute: String) -> CFTypeRef? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success else { return nil }
        return value
    }
}
