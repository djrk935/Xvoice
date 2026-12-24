import ApplicationServices
import CoreGraphics
import Foundation

/// The global shortcut: a keyboard event tap that feeds `HotkeyMachine` and keeps the shortcut's keys from the app.
@MainActor final class EventTap {
    private var machine: HotkeyMachine
    private let onAction: @MainActor (HotkeyAction) -> Void
    private var port: CFMachPort?
    private var source: CFRunLoopSource?

    init(machine: HotkeyMachine, onAction: @escaping @MainActor (HotkeyAction) -> Void) {
        self.machine = machine
        self.onAction = onAction
    }

    /// False when Accessibility isn't granted or the tap can't be made.
    func start() -> Bool {
        guard port == nil else { return true }
        // Checked first, so a missing grant never makes macOS ask
        guard AXIsProcessTrusted() else { return false }
        let mask = [CGEventType.keyDown, .keyUp, .flagsChanged].reduce(CGEventMask(0)) { $0 | 1 << $1.rawValue }
        // Retained by the tap until stop(), so the callback never sees a freed object
        let info = Unmanaged.passRetained(self).toOpaque()
        guard let port = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .defaultTap,
                                           eventsOfInterest: mask, callback: eventTapCallback, userInfo: info) else {
            Unmanaged<EventTap>.fromOpaque(info).release()
            return false
        }
        let source = CFMachPortCreateRunLoopSource(nil, port, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
        CGEvent.tapEnable(tap: port, enable: true)
        self.port = port
        self.source = source
        return true
    }

    func stop() {
        guard let port else { return }
        CGEvent.tapEnable(tap: port, enable: false)
        if let source { CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes) }
        CFMachPortInvalidate(port)
        self.port = nil
        source = nil
        Unmanaged.passUnretained(self).release()
    }

    /// Runs inside the tap callback: only the machine, never the recorder. True swallows the event.
    fileprivate func received(_ type: CGEventType, _ input: KeyInput?) -> Bool {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            if let port { CGEvent.tapEnable(tap: port, enable: true) }
            return false
        }
        guard let input else { return false }
        let (action, swallow) = machine.handle(input)
        if action != .none {
            let onAction = onAction
            DispatchQueue.main.async { onAction(action) }
        }
        return swallow
    }
}

private func eventTapCallback(proxy: CGEventTapProxy, type: CGEventType, event: CGEvent,
                              info: UnsafeMutableRawPointer?) -> Unmanaged<CGEvent>? {
    guard let info else { return Unmanaged.passUnretained(event) }
    let tap = Unmanaged<EventTap>.fromOpaque(info).takeUnretainedValue()
    let code = event.getIntegerValueField(.keyboardEventKeycode)
    let flags = event.flags
    // Our own typing passes untouched
    let input: KeyInput? = switch type {
    case _ where event.getIntegerValueField(.eventSourceUserData) == Typist.marker: nil
    case .keyDown: .keyDown(code: code, flags: flags, isRepeat: event.getIntegerValueField(.keyboardEventAutorepeat) != 0)
    case .keyUp: .keyUp(code: code, flags: flags)
    case .flagsChanged: .flagsChanged(code: code, flags: flags)
    default: nil
    }
    // The tap's run-loop source is on the main run loop, so this runs on the main thread
    let swallow = MainActor.assumeIsolated { tap.received(type, input) }
    return swallow ? nil : Unmanaged.passUnretained(event)
}
