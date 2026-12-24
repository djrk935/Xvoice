import AppKit
import SwiftUI

/// The menu-bar menu: Dictate's state, its last text, and the way back into the app while no window is open.
public struct MenuBarContent: View {
    let model: AppModel
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings

    public init(model: AppModel) {
        self.model = model
    }

    public var body: some View {
        let dictation = model.dictation
        Text(status)
            .onAppear { dictation.refresh() }
        Divider()
        Button("Copy Last Dictation") {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(dictation.lastText ?? "", forType: .string)
        }
        .disabled(dictation.lastText == nil)
        if dictation.canRetry {
            Button("Transcribe Last Recording Again") { Task { await dictation.retry() } }
        }
        Divider()
        // A menu-bar menu doesn't activate its app, so each of these does first
        Button("Open Voice Studio") {
            NSApp.activate()
            openWindow(id: "main")
        }
        Button("Set Up Dictate…") {
            NSApp.activate()
            openWindow(id: "dictate-setup")
        }
        Button("Settings…") {
            NSApp.activate()
            openSettings()
        }
        Divider()
        Button("Quit Voice Studio") { NSApp.terminate(nil) }
            .keyboardShortcut("q")
    }

    private var status: String {
        let dictation = model.dictation
        if dictation.secureInput { return "Another app is protecting typing right now, so the shortcut can’t be heard." }
        switch dictation.state {
        case .notSetUp: return "Set up Dictate to use it in any app"
        case .idle: return "\(dictation.preset.title) to dictate in any app"
        case .recording: return "Listening…"
        case .transcribing: return "Transcribing…"
        case .notice(let message): return message
        }
    }
}

extension DictationController {
    /// The menu-bar icon for the current state.
    public var menuSymbol: String {
        switch state {
        case .notSetUp: "mic.slash"
        case .idle, .notice: "mic"
        case .recording: "mic.fill"
        case .transcribing: "waveform"
        }
    }
}
