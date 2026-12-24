import Foundation

enum NavigationDecision: Equatable, Sendable { case allow, openInBrowser, block }

/// The web view's decisions, kept pure so they can be tested without a window.
enum WebPolicy {
    /// Only our page loads inside the app; a clicked link elsewhere opens in the default browser.
    static func navigation(_ url: URL, port: Int, userActivated: Bool) -> NavigationDecision {
        switch url.scheme?.lowercased() {
        case "http", "https":
            // Another port on this Mac is never a page of ours, clicked or not
            if isLoopback(url.host()) { return url.scheme?.lowercased() == "http" && url.port == port ? .allow : .block }
            return userActivated ? .openInBrowser : .block
        case "mailto":
            return userActivated ? .openInBrowser : .block
        case "about":
            return url.absoluteString == "about:blank" ? .allow : .block
        case "blob":
            guard let inner = URL(string: String(url.absoluteString.dropFirst("blob:".count))) else { return .block }
            return navigation(inner, port: port, userActivated: false) == .allow ? .allow : .block
        default:
            return .block
        }
    }

    static func download(mimeCanShow: Bool, contentDisposition: String?) -> Bool {
        let disposition = contentDisposition?.trimmingCharacters(in: .whitespaces).lowercased() ?? ""
        return disposition.hasPrefix("attachment") || !mimeCanShow
    }

    static func allowsMicrophone(host: String, port: Int, ours: Int) -> Bool {
        isLoopback(host) && port == ours
    }

    /// The page's `{route}` message; anything else is ignored.
    static func route(_ body: Any) -> Tool? {
        ((body as? [String: Any])?["route"] as? String).flatMap(Tool.from(route:))
    }

    static func safeFileName(_ suggested: String) -> String {
        var name = String(String.UnicodeScalarView(suggested.unicodeScalars.filter {
            $0 != "/" && $0 != ":" && !CharacterSet.controlCharacters.contains($0)
        }))
        while name.hasPrefix(".") { name.removeFirst() }
        let ext = (name as NSString).pathExtension
        let tail = ext.isEmpty || ext.utf8.count > 16 ? "" : "." + ext
        var stem = tail.isEmpty ? name : (name as NSString).deletingPathExtension
        while stem.utf8.count + tail.utf8.count > 255 { stem.removeLast() }
        name = stem + tail
        return name.isEmpty ? "Voice Studio export" : name
    }

    private static func isLoopback(_ host: String?) -> Bool {
        host == "127.0.0.1" || host?.lowercased() == "localhost"
    }
}
