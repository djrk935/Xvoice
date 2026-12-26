import Foundation
import Observation
import WebKit

/// The app's one web view, alive as long as the app, so closing the window keeps the page and its jobs.
@MainActor @Observable public final class WebStore {
    nonisolated static let messageHandler = "voiceStudio"
    nonisolated static let nativeClassScript = "document.documentElement.classList.add('native');"
    /// `?.`: a page from before Quit's save has no beforeQuit
    nonisolated static let beforeQuitScript = "await window.\(messageHandler)?.beforeQuit?.()"
    nonisolated static let rememberDictationScript = "window.\(messageHandler)?.rememberDictation(text)"

    @ObservationIgnored public let webView: WKWebView
    /// The tool the page shows; nil until the page first says.
    public private(set) var route: Tool?
    /// The port of the engine the page was loaded from.
    @ObservationIgnored private(set) var port: Int?

    @ObservationIgnored private var coordinator: WebCoordinator?
    @ObservationIgnored private var pageReady = false
    @ObservationIgnored private var pendingDictations: [String] = []

    public init() {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()  // keeps the page's localStorage between launches
        configuration.mediaTypesRequiringUserActionForPlayback = []
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        let content = configuration.userContentController
        content.addUserScript(WKUserScript(source: Self.nativeClassScript, injectionTime: .atDocumentStart,
                                           forMainFrameOnly: true))
        webView = WKWebView(frame: .zero, configuration: configuration)
        #if DEBUG
        webView.isInspectable = true
        #endif
        let proxy = MessageProxy()
        content.add(proxy, name: Self.messageHandler)
        let coordinator = WebCoordinator()
        webView.navigationDelegate = coordinator
        webView.uiDelegate = coordinator
        self.coordinator = coordinator
        proxy.store = self
        coordinator.store = self
    }

    /// The engine is ready on `port`: the first load of a launch, Try Again on the same port, or a new port.
    public func open(port: Int) {
        if self.port == nil { load(port: port, tool: nil) }
        else if self.port == port { reload() }
        else { load(port: port, tool: route) }
    }

    /// `tool` nil lets the page's first-visit rule pick (Models when no model is installed, else Library).
    public func load(port: Int, tool: Tool?) {
        self.port = port
        pageReady = false
        webView.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/\(tool?.hash ?? "")")!))
    }

    /// Keeps the hash, so `#/dub/<id>` survives.
    public func reload() {
        guard let port else { return }
        pageReady = false
        if webView.url == nil { load(port: port, tool: route) } else { webView.reload() }
    }

    /// Nothing when the page already shows `tool`, so `#/dub/<id>` keeps its job.
    public func show(_ tool: Tool) {
        guard tool != route else { return }
        route = tool  // the page's next {route} message corrects this if the pick didn't land
        guard pageReady else { return }
        webView.callAsyncJavaScript("location.hash = hash", arguments: ["hash": tool.hash], in: nil, in: .page)
    }

    /// Adds a native dictation to the page's Dictate history, once the page has loaded.
    public func rememberDictation(_ text: String) async {
        guard pageReady else {
            pendingDictations.append(text)
            return
        }
        _ = try? await webView.callAsyncJavaScript(Self.rememberDictationScript,
                                                   arguments: ["text": text], contentWorld: .page)
    }

    /// Quit fires no pagehide: the page saves what was typed, in turn after its other saves, while the engine runs;
    /// 2 s at most.
    public func beforeQuit() async {
        guard pageReady else { return }
        await waitAtMost(.seconds(2), on: ContinuousClock()) {
            _ = try? await self.webView.callAsyncJavaScript(Self.beforeQuitScript, contentWorld: .page)
        }
    }

    func received(_ body: Any) {
        if let tool = WebPolicy.route(body) { route = tool }
    }

    func pageFinished() {
        pageReady = true
        let texts = pendingDictations
        pendingDictations = []
        Task { for text in texts { await rememberDictation(text) } }
    }

    func contentProcessEnded() {
        reload()
    }
}

/// WebKit keeps its message handlers for the web view's lifetime; this keeps the store out of that cycle.
@MainActor private final class MessageProxy: NSObject, WKScriptMessageHandler {
    weak var store: WebStore?

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame else { return }
        store?.received(message.body)
    }
}

/// Waits for `work`, but never past `limit`: a page's script can't be cancelled, so one that hangs is left running.
@MainActor func waitAtMost(_ limit: Duration, on clock: any Clock<Duration>,
                           for work: @escaping @MainActor () async -> Void) async {
    let (ended, end) = AsyncStream<Void>.makeStream()  // the first finish() ends the wait; a second one does nothing
    let deadline = Task { try? await clock.sleep(for: limit); end.finish() }
    Task { await work(); end.finish() }
    for await _ in ended {}
    deadline.cancel()
}
