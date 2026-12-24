import AVFoundation
import SwiftUI

/// The Dictate in Any App window: what it does, and the two permissions and the shortcut it needs.
public struct DictateSetupView: View {
    let model: AppModel
    @State private var microphone = Permissions.microphone
    @State private var accessibility = Permissions.accessibilityGranted

    public init(model: AppModel) {
        self.model = model
    }

    public var body: some View {
        @Bindable var dictation = model.dictation
        Form {
            Section {
                Text("Hold Fn + Space in any app, speak, and let go: Voice Studio types what you said where the cursor is. Your speech is turned into text on this Mac and never leaves it.")
                    .fixedSize(horizontal: false, vertical: true)
            }
            Section {
                LabeledContent("Microphone") {
                    HStack {
                        Text(microphoneStatus)
                        if microphone != .authorized { Button("Allow", action: allowMicrophone) }
                    }
                }
                VStack(alignment: .leading, spacing: 6) {
                    LabeledContent("Accessibility") {
                        HStack {
                            Text(accessibility ? "Allowed" : "Not allowed")
                            if !accessibility {
                                Button("Open System Settings") {
                                    Permissions.requestAccessibility()
                                    Permissions.openAccessibilitySettings()
                                }
                            }
                        }
                    }
                    Text("Voice Studio needs Accessibility access to notice the shortcut and type for you. If Voice Studio is already on in the list, turn it off and on again.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Picker("Shortcut", selection: $dictation.preset) {
                    ForEach(HotkeyPreset.allCases) { Text($0.title).tag($0) }
                }
            }
        }
        .formStyle(.grouped)
        .frame(width: 520)
        .task {
            // System Settings changes these while the window is open
            while !Task.isCancelled {
                microphone = Permissions.microphone
                accessibility = Permissions.accessibilityGranted
                try? await Task.sleep(for: .seconds(1))
            }
        }
    }

    private var microphoneStatus: String {
        switch microphone {
        case .authorized: "Allowed"
        case .notDetermined: "Not asked yet"
        default: "Not allowed"
        }
    }

    private func allowMicrophone() {
        // macOS asks only once; after a No, the switch is in System Settings
        guard microphone == .notDetermined else { return Permissions.openMicrophoneSettings() }
        Task {
            _ = await Permissions.requestMicrophone()
            microphone = Permissions.microphone
        }
    }
}
