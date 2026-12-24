import AppKit
import SwiftUI

/// Settings: General (the engine's folder and port) and Dictate (shortcut and language).
public struct SettingsView: View {
    let model: AppModel

    public init(model: AppModel) {
        self.model = model
    }

    public var body: some View {
        TabView {
            Tab("General", systemImage: "gearshape") { GeneralSettings() }
            Tab("Dictate", systemImage: "mic") { DictateSettings(model: model) }
        }
        .frame(width: 520)
    }
}

private struct GeneralSettings: View {
    @AppStorage("engine.dir") private var engineDir = ""
    @AppStorage("engine.port") private var port = EngineConfig.defaultPort

    var body: some View {
        Form {
            LabeledContent("Engine folder") {
                HStack {
                    Text(engineDir.isEmpty ? EngineConfig.engineDir(defaults: .standard, bundle: .main).path : engineDir)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .textSelection(.enabled)
                    Button("Choose…", action: chooseFolder)
                }
            }
            TextField("Port", value: $port, format: .number.grouping(.never), prompt: Text("1024–65535"))
            if !(1024...65535).contains(port) {
                Text("Use a port from 1024 to 65535.")
                    .foregroundStyle(.red)
            }
            Text("Changes apply after Try Again or the next start. Dictate history and the open narration belong to the port: they come back when you return to it.")
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .formStyle(.grouped)
    }

    private func chooseFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.directoryURL = EngineConfig.engineDir(defaults: .standard, bundle: .main)
        if panel.runModal() == .OK, let url = panel.url { engineDir = url.path }
    }
}

private struct DictateSettings: View {
    let model: AppModel
    @State private var languages: [Language] = []

    var body: some View {
        @Bindable var dictation = model.dictation
        Form {
            Picker("Shortcut", selection: $dictation.preset) {
                ForEach(HotkeyPreset.allCases) { Text($0.title).tag($0) }
            }
            Picker("Language", selection: $dictation.language) {
                Text("Automatic").tag("auto")
                ForEach(languages) { Text($0.name).tag($0.code) }
                // A saved language stays visible while the list loads, or when the engine isn't ready
                if dictation.language != "auto" && !languages.contains(where: { $0.code == dictation.language }) {
                    Text(dictation.language).tag(dictation.language)
                }
            }
        }
        .formStyle(.grouped)
        .task(id: model.engine.port) { languages = await Self.languages(port: model.engine.port) }
    }

    private struct Language: Decodable, Identifiable, Hashable {
        let code: String
        let name: String
        var id: String { code }
    }

    /// Whisper's languages; its first call imports Whisper's tables, about 2 s.
    private static func languages(port: Int?) async -> [Language] {
        guard let port,
              let data = try? await EngineRPC.call("stt.languages", port: port, timeout: 30, session: EngineRPC.session)
        else { return [] }
        return (try? JSONDecoder().decode([Language].self, from: data)) ?? []
    }
}
