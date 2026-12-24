import SwiftUI
import WebKit

/// Shows the store's one web view; SwiftUI gets the same instance every time.
struct WebView: NSViewRepresentable {
    let store: WebStore

    func makeNSView(context: Context) -> WKWebView { store.webView }
    func updateNSView(_ webView: WKWebView, context: Context) {}
}
