import AppKit
import ApplicationServices
import AVFoundation

/// Microphone and Accessibility: status, requests and the System Settings panes.
enum Permissions {
    static var accessibilityGranted: Bool { AXIsProcessTrusted() }

    /// Adds Voice Studio to the Accessibility list and shows macOS's own prompt.
    static func requestAccessibility() {
        // The literal key: Swift 6 rejects the SDK's kAXTrustedCheckOptionPrompt global
        _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary)
    }

    static var microphone: AVAuthorizationStatus { AVCaptureDevice.authorizationStatus(for: .audio) }

    static func requestMicrophone() async -> Bool {
        switch microphone {
        case .authorized: true
        case .notDetermined: await AVCaptureDevice.requestAccess(for: .audio)
        default: false
        }
    }

    static func openAccessibilitySettings() {
        open("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")
    }

    static func openMicrophoneSettings() {
        open("x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone")
    }

    private static func open(_ url: String) {
        NSWorkspace.shared.open(URL(string: url)!)
    }
}
