import AppKit
import WebKit

/// Navigation, downloads, file pickers and the microphone for the page; the decisions live in `WebPolicy`.
@MainActor final class WebCoordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    weak var store: WebStore?

    private func decide(_ action: WKNavigationAction) -> NavigationDecision {
        guard let url = action.request.url, let port = store?.port else { return .block }
        return WebPolicy.navigation(url, port: port, userActivated: action.navigationType == .linkActivated)
    }

    // MARK: Navigation

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping @MainActor (WKNavigationActionPolicy) -> Void) {
        switch decide(navigationAction) {
        case .allow:
            decisionHandler(navigationAction.shouldPerformDownload ? .download : .allow)
        case .openInBrowser:
            if let url = navigationAction.request.url { NSWorkspace.shared.open(url) }
            decisionHandler(.cancel)
        case .block:
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping @MainActor (WKNavigationResponsePolicy) -> Void) {
        let disposition = (navigationResponse.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition")
        let download = WebPolicy.download(mimeCanShow: navigationResponse.canShowMIMEType, contentDisposition: disposition)
        decisionHandler(download ? .download : .allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        store?.pageFinished()
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        store?.contentProcessEnded()
    }

    // MARK: Downloads

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String) async -> URL? {
        let panel = NSSavePanel()
        panel.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        panel.nameFieldStringValue = WebPolicy.safeFileName(suggestedFilename)
        let window = download.webView?.window
        let answer = if let window { await panel.beginSheetModal(for: window) } else { await panel.begin() }
        guard answer == .OK, let url = panel.url else { return nil }  // nil: WebKit cancels the download
        if FileManager.default.fileExists(atPath: url.path) {
            // WebKit can't write over a file, and nothing is ever hard-deleted: Replace moves the old one to the Trash
            do { try FileManager.default.trashItem(at: url, resultingItemURL: nil) } catch {
                alert(error, window: window)
                return nil
            }
        }
        return url
    }

    func download(_ download: WKDownload, didFailWithError error: any Error, resumeData: Data?) {
        let error = error as NSError
        if error.domain == NSURLErrorDomain && error.code == NSURLErrorCancelled { return }  // Cancel in the save panel
        alert(error, window: download.webView?.window)
    }

    private func alert(_ error: any Error, window: NSWindow?) {
        let alert = NSAlert()
        alert.messageText = "The file couldn’t be saved."
        alert.informativeText = error.localizedDescription
        if let window { alert.beginSheetModal(for: window) } else { alert.runModal() }
    }

    // MARK: Page UI

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping @MainActor ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        let done = { (answer: NSApplication.ModalResponse) in completionHandler(answer == .OK ? panel.urls : nil) }
        if let window = webView.window { panel.beginSheetModal(for: window, completionHandler: done) } else { panel.begin(completionHandler: done) }
    }

    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping @MainActor (WKPermissionDecision) -> Void) {
        let ours = store?.port ?? 0
        let allowed = type == .microphone && WebPolicy.allowsMicrophone(host: origin.host, port: origin.port, ours: ours)
        decisionHandler(allowed ? .grant : .deny)
    }

    /// `target="_blank"` and `window.open`: never a second web view.
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if decide(navigationAction) == .openInBrowser, let url = navigationAction.request.url {
            NSWorkspace.shared.open(url)
        }
        return nil
    }
}
