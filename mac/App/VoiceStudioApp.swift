import AppKit
import SwiftUI
import VoiceStudioKit

@main
struct VoiceStudioApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    var body: some Scene {
        let model = delegate.model
        Window("Voice Studio", id: "main") {
            MainView(model: model)
        }
        .commands { AppCommands(model: model) }

        Window("Dictate in Any App", id: "dictate-setup") {
            DictateSetupView(model: model)
        }
        .windowResizability(.contentSize)
        .defaultLaunchBehavior(.suppressed)

        Settings {
            SettingsView(model: model)
        }

        MenuBarExtra("Voice Studio", systemImage: model.dictation.menuSymbol) {
            MenuBarContent(model: model)
        }
        .menuBarExtraStyle(.menu)
    }
}

/// The app keeps running with no window (Dictate lives in the menu bar), and stops its own engine on Quit.
@MainActor final class AppDelegate: NSObject, NSApplicationDelegate {
    let model = AppModel()
    private var quitting = false

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if !hasVisibleWindows { model.openMainWindow?() }
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !quitting else { return .terminateLater }
        quitting = true
        Task {
            await model.web.beforeQuit()  // first, while the engine is still there to save what the page sends
            await model.engine.stopForQuit()  // an engine started in a terminal keeps running
            sender.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }
}
