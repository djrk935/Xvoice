import Foundation

/// The page's tools, in its sidebar order; `rawValue` is the page's route.
public enum Tool: String, CaseIterable, Identifiable, Sendable {
    case library, clone, analyze, design, narrate, dub, dictate, transcribe, changer, models

    /// Every tool but Models, which sits apart at the bottom of the sidebar.
    public static let main = Array(allCases.dropLast())

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .library: "Voice Library"
        case .clone: "Clone"
        case .analyze: "Analyze & Clone"
        case .design: "Design"
        case .narrate: "Narrate"
        case .dub: "Dub"
        case .dictate: "Dictate"
        case .transcribe: "Transcribe"
        case .changer: "Voice Changer"
        case .models: "Models"
        }
    }

    public var symbol: String {
        switch self {
        case .library: "books.vertical"
        case .clone: "person.crop.circle.badge.plus"
        case .analyze: "waveform.badge.magnifyingglass"
        case .design: "wand.and.stars"
        case .narrate: "text.book.closed"
        case .dub: "film"
        case .dictate: "mic"
        case .transcribe: "captions.bubble"
        case .changer: "person.wave.2"
        case .models: "square.stack.3d.down.right"
        }
    }

    public var hash: String { "#/" + rawValue }

    /// `"dub"` and `"dub/<id>"` are both Dub.
    public static func from(route: String) -> Tool? {
        Tool(rawValue: String(route.prefix { $0 != "/" }))
    }
}
