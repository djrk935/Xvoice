import SwiftUI

/// The Go menu (the nine main tools on ⌘1–⌘9, Models apart) and Reload Page (⌘R) in the View menu.
public struct AppCommands: Commands {
    let model: AppModel

    public init(model: AppModel) {
        self.model = model
    }

    public var body: some Commands {
        CommandMenu("Go") {
            ForEach(Array(Tool.main.enumerated()), id: \.element) { index, tool in
                Button(tool.title) { model.web.show(tool) }
                    .keyboardShortcut(KeyEquivalent(Character(String(index + 1))), modifiers: .command)
            }
            Divider()
            Button(Tool.models.title) { model.web.show(.models) }
        }
        CommandGroup(before: .sidebar) {
            Button("Reload Page") { model.web.reload() }
                .keyboardShortcut("r", modifiers: .command)
            Divider()
        }
    }
}
