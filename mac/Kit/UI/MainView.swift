import AppKit
import SwiftUI

/// The window: the tools in a native sidebar, the page (or the engine's status) beside it.
public struct MainView: View {
    let model: AppModel
    @State private var selection: Tool?
    @Environment(\.openWindow) private var openWindow
    @AppStorage("dictate.setupShown") private var setupShown = false

    public init(model: AppModel) {
        self.model = model
    }

    public var body: some View {
        NavigationSplitView {
            List(selection: $selection) {
                Section {
                    ForEach(Tool.main) { tool in
                        Label(tool.title, systemImage: tool.symbol).tag(tool)
                    }
                }
                Section {
                    Label(Tool.models.title, systemImage: Tool.models.symbol).tag(Tool.models)
                }
            }
            .navigationSplitViewColumnWidth(min: 180, ideal: 210)
        } detail: {
            detail.navigationTitle(selection?.title ?? "Voice Studio")
        }
        .frame(minWidth: 900, minHeight: 600)
        .onChange(of: selection) { _, tool in
            if let tool { model.web.show(tool) } else { selection = model.web.route }  // a deselect: the page still shows its tool
        }
        .onChange(of: model.web.route, initial: true) { _, route in
            selection = route
        }
        .onAppear { model.openMainWindow = { [openWindow] in openWindow(id: "main") } }
        // The Dictate setup window opens by itself once, after the first successful engine start
        .onChange(of: model.engine.port, initial: true) { _, port in
            guard port != nil, !setupShown else { return }
            setupShown = true
            openWindow(id: "dictate-setup")
        }
    }

    @ViewBuilder private var detail: some View {
        if case .ready = model.engine.state {
            WebView(store: model.web)
        } else {
            let log = EngineProcess.logURL
            EngineStatusView(
                state: model.engine.state,
                retry: { Task { await model.engine.restart() } },
                showLog: FileManager.default.fileExists(atPath: log.path)
                    ? { NSWorkspace.shared.activateFileViewerSelecting([log]) } : nil)
        }
    }
}
