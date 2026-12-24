import SwiftUI

/// What the window shows while the engine isn't ready.
struct EngineStatusView: View {
    let state: EngineSupervisor.State
    let retry: () -> Void
    /// nil when there is no log to show.
    let showLog: (() -> Void)?

    /// Plain Strings, not localized keys: a key would print the port as "8,765".
    nonisolated static func copy(_ state: EngineSupervisor.State) -> (title: String, message: String?, log: String?) {
        guard case .failed(let failure) = state else {
            return ("Starting Voice Studio…", "The first start after an update can take a minute.", nil)
        }
        switch failure {
        case .notSetUp(let path):
            return ("Voice Studio’s engine isn’t set up.", "Run uv sync in \(path), then choose Try Again.", nil)
        case .portTaken(let port):
            return ("Another program is using port \(port).",
                    "Quit it, or choose another port in Settings, then choose Try Again.", nil)
        case .otherEngine:
            return ("Voice Studio is already running on another port.",
                    "Quit it, or set its port in Settings, then choose Try Again.", nil)
        case .exited(_, let log): return ("The engine stopped.", nil, log.isEmpty ? nil : log)
        case .timedOut(let log): return ("The engine didn’t start in time.", nil, log.isEmpty ? nil : log)
        case .lost: return ("The engine stopped answering.", nil, nil)
        }
    }

    var body: some View {
        let copy = Self.copy(state)
        VStack(spacing: 12) {
            if state == .starting { ProgressView().controlSize(.large).padding(.bottom, 8) }
            Text(copy.title).font(.title2.weight(.semibold))
            if let message = copy.message {
                Text(message).foregroundStyle(.secondary).textSelection(.enabled)
            }
            if let log = copy.log {
                ScrollView {
                    Text(log)
                        .font(.system(.callout, design: .monospaced))
                        .multilineTextAlignment(.leading)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(10)
                }
                .frame(maxWidth: 720, maxHeight: 260)
                .background(.quaternary.opacity(0.5), in: .rect(cornerRadius: 6))
                .accessibilityLabel("Engine log")
            }
            if case .failed(let failure) = state {
                HStack {
                    Button("Try Again", action: retry).keyboardShortcut(.defaultAction)
                    if let showLog, failure.endsWithLog { Button("Show Log", action: showLog) }
                }
                .padding(.top, 8)
            }
        }
        .multilineTextAlignment(.center)
        .padding(40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

private extension EngineSupervisor.Failure {
    var endsWithLog: Bool {
        switch self {
        case .exited, .timedOut, .lost: true
        case .notSetUp, .portTaken, .otherEngine: false
        }
    }
}
