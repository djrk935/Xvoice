# Voice Studio — the Mac app

**Goal:** a double-clickable Voice Studio.app (personal build): a SwiftUI window with a native sidebar showing the existing Voice Studio page, an engine it starts and stops itself, file and save panels, the microphone inside the page, and system-wide Dictate (hold a shortcut in any app, speak, let go, the text is typed at the cursor) with a menu-bar icon.

**Architecture:** the app wraps the localhost page (`engine/voicestudio_engine/web`) in one `WKWebView` and adds native code only where a page can't reach: engine lifecycle, the sidebar and menus, open/save panels, microphone permission for the page, the global shortcut, recording, typing into other apps, and the menu-bar icon. The engine is the same `voicestudio` server the browser uses, started with `VS_NO_BROWSER=1`. Native dictation posts to the same `/api/stt` and records its history in the page's own Dictate history.

**Tech stack:** Swift 6 (language mode 6, strict concurrency), SwiftUI, WebKit, AVFoundation, ApplicationServices (Accessibility), CoreGraphics event taps, Swift Testing, XcodeGen 2.46; Xcode 27.2 on macOS 27. Engine side: four small page changes and a parent watch in `server.main`.

**Spec:** `docs/specs/2026-12-22-voice-studio-design.md` (§2 the window, sidebar and Dictate; §5 architecture and platform). Earlier plans this builds on: `2026-12-22-voice-studio-m1-foundation.md` (Tasks 3–7, replaced here) and `2026-12-22-voice-studio-m1-localhost.md` (the page and its guard).

## Decisions (my calls, autopilot)

1. **Native shell around the page, not a SwiftUI rewrite of nine tools.** The page is 3,573 lines of tested behaviour; a rewrite would duplicate every feature and double every later fix. The spec's "SwiftUI window with a sidebar" is met by a native `NavigationSplitView` sidebar; the page hides its own sidebar in the app. Single screens can move to SwiftUI later, one at a time.
2. **Personal build: the engine runs from this checkout.** The app runs `<engine dir>/.venv/bin/voicestudio`; the engine dir is baked in at build time (`$(SRCROOT)/../engine`) and can be changed in Settings. Bundling Python and ffmpeg moves to the release milestone with signing: Homebrew's ffmpeg is built with GPL parts (libx264), so bundling it is a licence decision for the user, not this build.
3. **Fixed port 8765, attach if Voice Studio already runs there.** The page keeps Dictate history and the current narration in `localStorage`, which belongs to the origin `http://127.0.0.1:<port>`; a random port per launch would lose both. A Voice Studio engine already answering on the port (started from a terminal) is used as is and never stopped by the app. Any other program on the port gets a clear screen and a port setting. The app never starts a second engine beside one already using the Voice Studio folders (two engines each read the other's jobs as interrupted). The app's web view keeps its own storage, separate from Safari's and Chrome's, so Dictate history from the browser page doesn't carry over.
4. **Deployment target macOS 15** (the spec's floor). SwiftUI's own `WebView` needs macOS 26, so the page lives in a `WKWebView` inside `NSViewRepresentable`.
5. **Ad-hoc signing, hardened runtime, no App Sandbox.** The sandbox blocks starting the engine and typing into other apps (spec §5). Ad-hoc signing means macOS asks for Microphone and Accessibility again after each rebuild, and the old Accessibility switch has to be turned off and on; Developer ID signing comes with the release milestone. Bundle ID `com.voicestudio.mac` (the foundation plan's placeholder): changing it later resets permissions and the page's stored data, so it is confirmed with the user before any release.
6. **Logic in a static library, app target thin.** `VoiceStudioKit` (static library) holds every type; `VoiceStudio` (app) holds `@main`, Info.plist, entitlements and the icon. Tests link the library only, so running them never launches the app, the engine, a permission prompt or the menu-bar icon.
7. **One `WKWebView` for the app's lifetime**, owned by the app model, not the window. Closing the window keeps the page (and its running jobs' polling) alive, and native dictations can always reach the page's history.
8. **Typing, not pasting.** Spec: "text is typed at the cursor". Text goes out as Unicode keyboard events in chunks of at most 20 UTF-16 units, split only between grapheme clusters, so the clipboard (and clipboard managers' history) never sees dictated text. If an app drops characters, a paste fallback is the upgrade. A space goes before a take when the character before the cursor calls for one, as the page joins takes in its own text box.
9. **Shortcut presets, not a key recorder.** "Configurable" is met by presets: Hold Fn + Space (spec default), Hold Right Option (for keyboards whose Fn key reports nothing), Off.
10. **Exports use a save panel.** A Mac app asks where to save; the panel opens in Downloads with the page's file name. Choosing Replace moves the old file to the Trash first (WebKit can't write over a file; nothing is ever hard-deleted).
11. **No updates, notifications or bundling in this milestone.** Sparkle needs signing; a "dub finished" notification is a later nicety.
12. **The engine exits with the app.** macOS has no parent-death signal: an app killed by force (crash, Force Quit, Xcode's Stop) would leave its engine running with gigabytes of models loaded, and the next launch would take it for a terminal engine it must never stop. The app passes `VS_PARENT_PID`; the engine stops itself when its parent goes. A terminal engine has no `VS_PARENT_PID` and is unaffected. An interrupted dub resumes at the next start (M7).

## Global Constraints

- macOS 15.0 deployment target, arm64 only, Swift language mode 6, `SWIFT_STRICT_CONCURRENCY = complete`.
- The app's only network traffic is to `127.0.0.1:<port>`. No telemetry, no update checks, no other host.
- The app never stops an engine it did not start, and never hard-deletes a file (`FileManager.trashItem` only).
- Every non-GET request the app sends itself carries `Origin: http://127.0.0.1:<port>` (the engine's guard returns 403 without it).
- The page keeps working unchanged in a normal browser: every page change is inert unless the app's `voiceStudio` message handler or the `native` class on `<html>` is present; the parent watch is inert without `VS_PARENT_PID`.
- User-facing words: plain sentences in the page's voice; the strings marked verbatim below are copied exactly.
- `mac/build/` and the generated `mac/VoiceStudio.xcodeproj` stay out of git (the root `.gitignore` already lists `build/` and `*.xcodeproj/`).
- Swift 6 rejects the SDK's global C vars (for example `kAXTrustedCheckOptionPrompt`): use the literal key string where the compiler refuses a constant.
- Agents don't commit; the orchestrator commits after checking.

## Review Focus

1. **A Voice Studio engine already on 8765** (started in a terminal): the app attaches, shows the page, and quitting the app leaves that engine running. Another program on 8765: the port screen, no crash. Another engine using the folders on a different port: the "already running" screen, no second engine. (Task 2: `attachesToRunningEngineAndNeverStopsIt`, `otherProgramOnPortFails`, `refusesWhenAnotherEngineHoldsTheFolders`.)
2. **The engine dies while the app is open** (crash, `kill`): the stopped screen with the last log lines and Try Again; Try Again starts a fresh engine and reloads the page. One slow answer never counts as a dead engine. (Task 2: `exitAfterReadyFails`, `restartLaunchesAgain`, `oneMissedProbeIsNotLost`.)
3. **Exports:** a Blob export (Transcribe's `.txt`), a server export with `content-disposition: attachment` (a multi-GB Dub MP4), Cancel in the save panel (nothing written, download cancelled), Replace (old file in the Trash). (Task 3: `downloadDecisions`, `suggestedNamesAreSafe`.)
4. **Global Dictate edge cases:** Accessibility not granted (no tap, the setup window explains); a password field or anything else holding Secure Event Input (macOS hides keys from other apps: the shortcut does nothing and the menu says why; if secure input comes on during a take, nothing is typed and the text is kept for Copy Last Dictation); a take under 0.3 s (ignored); the engine busy with a file (the recording is kept for Transcribe Last Recording Again); a Mac with no microphone (a notice, no crash); emoji and CJK text (typed whole, never split inside a grapheme); a second take into the same field (spaced). (Task 4: the `DictationController`, `Typist` and `Spacing` tests.)
5. **Navigation never leaves Voice Studio inside the app:** a file dropped outside a drop zone (would navigate to `file://`), a link to another site, `window.open`: blocked or opened in the default browser. (Task 3: `navigationPolicy`.)

---

## File structure

```
mac/
  project.yml                      XcodeGen: VoiceStudioKit (static lib), VoiceStudio (app), VoiceStudioTests
  build.sh                         generate + build (Release, into mac/build/) or test
  App/                             app target: VoiceStudioApp.swift, Info.plist, VoiceStudio.entitlements,
                                   Assets.xcassets (AppIcon)
  Kit/                             VoiceStudioKit
    AppModel.swift                 @MainActor @Observable: engine, web, dictation, selection; quit
    Tool.swift                     the sidebar's tools, titles, SF Symbols, routes
    Engine/EngineConfig.swift      engine dir, port, command, environment (pure)
    Engine/EngineRPC.swift         one POST /api/rpc call with a timeout; ping → ProbeResult
    Engine/EngineProcess.swift     Process, log file, stop (SIGTERM, then SIGKILL)
    Engine/EngineSupervisor.swift  attach / launch / wait / watch / restart (state machine)
    Engine/FolderLock.swift        is another engine using the Voice Studio folders?
    Web/WebStore.swift             the one WKWebView: configuration, user script, route bridge, history bridge
    Web/WebCoordinator.swift       navigation, downloads, open panel, microphone permission
    Web/WebPolicy.swift            pure: navigation, download and permission decisions; safe file names
    Web/WebView.swift              NSViewRepresentable
    UI/MainView.swift              NavigationSplitView + status screens
    UI/EngineStatusView.swift      starting / not set up / port taken / already running / stopped
    UI/AppCommands.swift           Go menu (⌘1–⌘9), Reload Page (⌘R)
    UI/SettingsView.swift          General (engine dir, port) and Dictate (shortcut, language)
    UI/DictateSetupView.swift      the explanation window (Microphone, Accessibility, shortcut)
    UI/MenuBarContent.swift        the menu-bar menu
    Dictate/Hotkey.swift           presets + pure state machine
    Dictate/EventTap.swift         CGEventTap wrapper
    Dictate/Recorder.swift         AVAudioEngine → 16 kHz mono Int16
    Dictate/WAV.swift              pure WAV encoding
    Dictate/SpeechClient.swift     POST /api/stt
    Dictate/Typist.swift           grapheme-safe chunks (pure) + keyboard events
    Dictate/Spacing.swift          pure: does a take need a space in front; reading the character before the caret
    Dictate/Permissions.swift      Microphone and Accessibility status, requests, System Settings links
    Dictate/DictationController.swift  @MainActor @Observable: the take from shortcut to typed text
  Tests/                           Swift Testing, one file per Kit file that has logic
  tools/make-icon.swift            draws the AppIcon PNGs (run once; PNGs committed)
engine/voicestudio_engine/server.py               parent watch (VS_PARENT_PID)
engine/voicestudio_engine/web/app.js, style.css   native mode: route messages, history hook, hidden sidebar,
                                                  microphone wording
```

---

### Task 1: Project, tools list, build script, icon

**Files:** create `mac/project.yml`, `mac/build.sh`, `mac/App/*`, `mac/Kit/Tool.swift`, `mac/Kit/AppModel.swift` (a stub the later tasks fill), `mac/tools/make-icon.swift`, `mac/Tests/ToolTests.swift`.

**Interfaces — produces:**
- `project.yml`: targets `VoiceStudioKit` (`library.static`, sources `Kit`), `VoiceStudio` (`application`, sources `App`, depends on `VoiceStudioKit`), `VoiceStudioTests` (`bundle.unit-test`, sources `Tests`, depends on `VoiceStudioKit`, no host app, setting `GENERATE_INFOPLIST_FILE YES` — without it Xcode refuses to sign the hostless test bundle). Settings: `MACOSX_DEPLOYMENT_TARGET 15.0`, `ARCHS arm64`, `SWIFT_VERSION 6.0`, `SWIFT_STRICT_CONCURRENCY complete`, `CODE_SIGN_IDENTITY "-"`, `ENABLE_HARDENED_RUNTIME YES` (app), `PRODUCT_BUNDLE_IDENTIFIER com.voicestudio.mac`, `VS_ENGINE_DIR $(SRCROOT)/../engine`. Scheme `VoiceStudio` builds the app and tests `VoiceStudioTests`.
- `Info.plist`: `CFBundleName` and `CFBundleDisplayName` "Voice Studio", `LSMinimumSystemVersion` 15.0, `VSEngineDir` = `$(VS_ENGINE_DIR)`, `NSMicrophoneUsageDescription` verbatim "Voice Studio uses the microphone to record your voice. Audio never leaves your Mac.", `LSApplicationCategoryType` `public.app-category.productivity`.
- `VoiceStudio.entitlements`: `com.apple.security.device.audio-input` true; nothing else.
- `build.sh`: `./build.sh` → `xcodegen generate` then a Release build with `-derivedDataPath build/DerivedData`, and the app copied to `mac/build/Voice Studio.app`; `./build.sh test` → `xcodebuild test -scheme VoiceStudio -destination 'platform=macOS,arch=arm64'` with its own derived-data path. Exits non-zero on failure.
- `public enum Tool: String, CaseIterable, Identifiable, Sendable` — cases in sidebar order `library, clone, analyze, design, narrate, dub, dictate, transcribe, changer, models`; `title` ("Voice Library", "Clone", "Analyze & Clone", "Design", "Narrate", "Dub", "Dictate", "Transcribe", "Voice Changer", "Models"); `symbol` (an SF Symbol name available on macOS 15); `hash` = `"#/" + rawValue`; `static func from(route: String) -> Tool?` (`"dub"` and `"dub/<id>"` → `.dub`; unknown → nil); `static let main` = the first nine (Models sits apart at the bottom).
- App icon: `tools/make-icon.swift` draws the page's mark (an amber `#e9a23b` disc on a dark rounded square, `#121311`) at 1024 px with CoreGraphics and writes the macOS AppIcon sizes (16–512 @1x/@2x) into `App/Assets.xcassets/AppIcon.appiconset` with its `Contents.json`.
- `VoiceStudioApp.swift` in this task: a window with a placeholder `Text("Voice Studio")`, so the project builds; Tasks 2–4 replace it.

**Tests:**
- `toolsMatchThePageNav` — reads `engine/voicestudio_engine/web/index.html` (path from `#filePath`), collects every `data-route` and link text: the same ten routes in the same order, the same titles (`&amp;` decoded).
- `symbolsExist` — `NSImage(systemSymbolName:accessibilityDescription:)` is non-nil for every tool.
- `routesParse` — `"dub/3f2a…"` → `.dub`; `"models"` → `.models`; `""`, `"nope"` → nil.

**Verify:** `cd mac && ./build.sh test` → tests pass; `./build.sh` → `mac/build/Voice Studio.app` exists and `codesign -dv` reports an ad-hoc signature with the hardened-runtime flag.

### Task 2: Engine — find, probe, start, watch, stop; the parent watch

**Files:** create `mac/Kit/Engine/*.swift`, `mac/Tests/EngineConfigTests.swift`, `EngineRPCTests.swift`, `EngineProcessTests.swift`, `EngineSupervisorTests.swift`; fill `AppModel` with the supervisor; modify `engine/voicestudio_engine/server.py` and `engine/tests/test_server.py`.

**Interfaces — consumes:** the engine's `voicestudio` script (`engine/.venv/bin/voicestudio`, `server.main`: honours `VS_PORT`, `VS_NO_BROWSER=1`; takes a shared `flock` on `<renders>/.engine.lock` while it runs; resumes an interrupted dub itself once listening) and `POST /api/rpc` → NDJSON whose last line is `{"result": {"version": "<v>"}}` for `{"method": "ping", "params": {}}`, or `{"error": {"code", "message"}}`.

**Engine change (parent watch):** in `server.main`, when `VS_PARENT_PID` is set to an integer, a daemon thread compares `os.getppid()` with it every second; once they differ it sets `server.should_exit = True`, and if the process is still alive 10 s later it calls `os._exit(0)`. The watch is a small function taking `getppid`, the parent pid, the server and a sleep function, so it is testable. Test in `test_server.py`: `test_parent_watch_stops_the_server` (stubbed `getppid` changes on the third call → `should_exit` true) and `test_no_parent_pid_no_watch`.

**Interfaces — produces:**
- `public struct EngineCommand: Equatable, Sendable { executable: URL; arguments: [String]; environment: [String: String] }`
- `enum EngineSetupError: Error, Equatable { case notFound(path: String) }`
- `enum EngineConfig`: `static let defaultPort = 8765`; `static func engineDir(defaults: UserDefaults, bundle: Bundle) -> URL` (UserDefaults key `engine.dir` wins over Info.plist `VSEngineDir`; returned as `.standardizedFileURL`, so messages show `<repo>/engine`, not `mac/../engine`); `static func port(defaults:) -> Int` (key `engine.port`, valid 1024–65535, else 8765); `static func command(engineDir: URL, port: Int, base: [String: String], parentPID: Int32) throws(EngineSetupError) -> EngineCommand` — executable `<dir>/.venv/bin/voicestudio` (must exist and be executable), no arguments, environment = `base` + `VS_PORT`, `VS_NO_BROWSER=1`, `VS_PARENT_PID`, `PYTHONUNBUFFERED=1`, and `PATH` = `/opt/homebrew/bin:/usr/local/bin:` + base `PATH` (a Finder-launched app gets `/usr/bin:/bin:/usr/sbin:/sbin`, where ffmpeg isn't); `static var foldersLock: URL` = `~/Library/Application Support/VoiceStudio/renders/.engine.lock` (`VS_RENDERS_DIR`'s default, as `server.main` sets it).
- `enum EngineRPC`: `static func call(_ method: String, params: [String: any Sendable] = [:], port: Int, timeout: TimeInterval, session: URLSession) async throws -> Data` — POST `http://127.0.0.1:<port>/api/rpc` with `Content-Type: application/json` and the Origin header, no cache, no proxy; returns the last NDJSON line's `result` as JSON data; an `error` line throws `RPCError(code:message:)`. `enum ProbeResult: Equatable, Sendable { case voiceStudio(version: String), free, other, slow }`; `static func probe(port: Int, session: URLSession) async -> ProbeResult` — ping with a 2 s timeout: connection refused → `.free`; timeout → `.slow`; a `result.version` → `.voiceStudio`; anything else → `.other`. `stt.languages` (Task 4) uses `call` with a 30 s timeout (its first call imports Whisper's tables, about 2 s).
- `final class EngineProcess: Sendable` (or an actor): `static func launch(_ command: EngineCommand, log: URL, onExit: @escaping @Sendable (Int32) -> Void) throws -> EngineProcess`; stdout and stderr appended to the log; before launch a log over 10 MB moves to `engine.1.log`; `func stop() async` → SIGTERM, wait up to 5 s, then SIGKILL; `var isRunning: Bool`. Log at `~/Library/Logs/VoiceStudio/engine.log`. `static func tail(_ log: URL, lines: Int) -> String`.
- `enum FolderLock { static func heldByAnotherEngine(_ lock: URL) -> Bool }` — creates the folder if needed, opens the file, tries `flock(LOCK_EX | LOCK_NB)`, releases and closes at once; true when the lock is held.
- `@MainActor @Observable public final class EngineSupervisor` — `enum State: Equatable { case starting, ready(port: Int, owned: Bool), failed(Failure) }`, `enum Failure: Equatable { case notSetUp(path: String), portTaken(port: Int), otherEngine, exited(code: Int32, log: String), timedOut(log: String), lost }`; `init(port:, command:, probe:, foldersInUse:, launch:, clock:)` with closures injected (tests stub them); `func start() async`, `func restart() async`, `func stopForQuit() async` (stops only an owned engine), `var port: Int?` (the ready port).
- Rules:
  - `start()` probes — `.voiceStudio` → `ready(owned: false)`; `.other` → `portTaken`; `.slow` → probe again, up to three tries in all, then `portTaken`; `.free` → `foldersInUse()` true → `otherEngine`; else build the command (`notSetUp` on error), launch (a launch that throws → `notSetUp`: the venv script names an absolute interpreter, so a moved folder passes the exists check and then fails to spawn), probe every 0.25 s until `.voiceStudio` (→ `ready(owned: true)`), the process exiting (→ `exited` with the last 20 log lines) or 60 s passing (→ stop it, `timedOut`).
  - While ready, probe every 5 s: an owned engine whose process exited → `exited` at once; a refused connection to an attached engine → `lost` at once; otherwise `lost` only after three probes in a row that aren't `.voiceStudio` (about 15 s). The watcher never stops a still-running owned engine itself; Try Again does.
  - `restart()` = stop an owned engine, then `start()`.

**Tests (stubs; no real engine):**
- `commandFindsTheVenvScript`, `commandMissingScriptIsNotSetUp`, `commandEnvironment` (VS_PORT, VS_NO_BROWSER, VS_PARENT_PID, PATH prefix, base vars kept), `portSettingValidated`, `engineDirIsStandardized`.
- `probeParsesPing` / `probeRefusedIsFree` / `probeTimeoutIsSlow` / `probeOtherServerIsOther` / `rpcErrorLineThrows` — `URLProtocol` stub; the request carries `Origin: http://127.0.0.1:<port>` and method POST. Swift Testing runs suites in parallel: each suite that stubs URL loading has its own `URLProtocol` subclass and is `.serialized`.
- `processLogsAndReportsExit` — launches a temporary shell script that prints two lines and exits 3: the log has both lines, `onExit(3)` fires. `stopTerminatesThenKills` — a script that traps TERM and keeps running is killed within ~5 s.
- `folderLockSeesAHolder` — a held `flock` on a temp file → true; released → false.
- `attachesToRunningEngineAndNeverStopsIt` — probe `.voiceStudio` → `ready(owned: false)`; `stopForQuit()` stops nothing; launch never called.
- `otherProgramOnPortFails`, `slowProbeIsRetriedBeforePortTaken`, `refusesWhenAnotherEngineHoldsTheFolders`, `launchErrorIsNotSetUp`, `launchesWhenFreeAndWaitsForPing`, `timesOutAfter60s` (injected clock), `exitBeforeReadyFails`, `exitAfterReadyFails`, `oneMissedProbeIsNotLost`, `restartLaunchesAgain`, `lostWhenAttachedEngineGoesAway`.

**Verify:** `./build.sh test` and `cd engine && uv run pytest -q tests/test_server.py` pass.

### Task 3: The window — sidebar, page, panels, downloads, microphone; page changes

**Files:** create `mac/Kit/Web/*.swift`, `mac/Kit/UI/MainView.swift`, `EngineStatusView.swift`, `AppCommands.swift`; `mac/Tests/WebPolicyTests.swift`, `WebContractTests.swift`; modify `engine/voicestudio_engine/web/app.js`, `style.css`; `AppModel` gains the web store; `VoiceStudioApp` shows `MainView`.

**Page changes (inert in a browser):**
- `style.css`: `html.native .sidebar { display: none; }` and `html.native body { grid-template-columns: minmax(0, 1fr); }`, placed so the narrow-window rules can't bring the sidebar back.
- `app.js` `route()`: after `current = r`, `window.webkit?.messageHandlers?.voiceStudio?.postMessage({ route: r });`.
- `app.js`: split `addDictation(text)` into the text-box part and `rememberDictation(text)` (history: reload, unshift `{id, text, at}`, cap 200, save, render — unchanged behaviour); `addDictation` calls it. Expose `window.voiceStudio = Object.freeze({ rememberDictation });`.
- `app.js` `micProblem`: for `NotAllowedError` / `SecurityError`, when `document.documentElement.classList.contains('native')`, return verbatim "Voice Studio can’t use the microphone. Allow it in System Settings › Privacy & Security › Microphone, then try again." (the app has no address bar); browsers keep today's text.

**Interfaces — produces:**
- `enum WebPolicy` (pure): `static func navigation(_ url: URL, port: Int, userActivated: Bool) -> NavigationDecision` with `enum NavigationDecision { case allow, openInBrowser, block }` — allow `http://127.0.0.1:<port>` and `http://localhost:<port>` (any path), `about:blank`, `blob:` of our origin; `http`/`https`/`mailto` elsewhere → `openInBrowser` when user-activated, else `block`; `file:` and everything else → `block`. `static func download(mimeCanShow: Bool, contentDisposition: String?) -> Bool` (download when the disposition starts with `attachment` or WebKit can't show the type). `static func allowsMicrophone(host: String, port: Int, ours: Int) -> Bool` (127.0.0.1 or localhost, our port). `static func safeFileName(_ suggested: String) -> String` (drops `/`, `:` and control characters, no leading dot, at most 255 UTF-8 bytes keeping the extension, empty → "Voice Studio export").
- `@MainActor @Observable public final class WebStore` — owns `let webView: WKWebView`. Configuration: default website data store (persists `localStorage`), a document-start main-frame user script adding `native` to `document.documentElement.classList`, a `voiceStudio` script message handler held through a weak proxy, `mediaTypesRequiringUserActionForPlayback = []`, `javaScriptCanOpenWindowsAutomatically = false`, `isInspectable = true` in Debug builds only. API:
  - `func load(port: Int, tool: Tool?)` — the first load of a launch passes nil and loads `http://127.0.0.1:<port>/` with no hash, so the page's own first-visit rule (Models when no model is installed, else Library) applies and its first `{route}` message sets the sidebar; a load on a new port passes the current route.
  - `func reload()` — Try Again on the same port; keeps the hash (`#/dub/<id>` survives).
  - `func show(_ tool: Tool)` — sets `location.hash` with `callAsyncJavaScript` and an argument, never string-built script.
  - `var route: Tool` — updated from `{route}` messages; malformed messages ignored.
  - `func rememberDictation(_ text: String) async` — calls `window.voiceStudio?.rememberDictation(text)` with `callAsyncJavaScript(arguments:)` in the page world; queued until the page has finished loading, flushed on `didFinish`.
- `WebCoordinator` (navigation, UI and download delegate):
  - navigation actions through `WebPolicy.navigation` (`openInBrowser` → `NSWorkspace.shared.open`);
  - `navigationAction.shouldPerformDownload` or `WebPolicy.download(...)` on the response → `.download`; `webView(_:navigationAction:didBecome:)` and `webView(_:navigationResponse:didBecome:)` set `download.delegate = self` (without them no destination is ever asked for);
  - download destination (the async `decideDestinationUsing`) → `NSSavePanel` as a sheet on `webView.window`, or `panel.begin` when the web view has no window, starting in Downloads with `safeFileName(suggestedFilename)`; Cancel → `nil` (WebKit cancels); an existing file at the chosen URL → `FileManager.trashItem` first; a failed download → an `NSAlert` "The file couldn’t be saved." with WebKit's description;
  - `runOpenPanelWith` → `NSOpenPanel` (multiple selection and directories as WebKit asks);
  - `requestMediaCapturePermissionFor` → `.grant` only when `WebPolicy.allowsMicrophone` and the type is microphone, else `.deny`;
  - `createWebViewWith` (target=_blank, `window.open`) → `openInBrowser` rules, returns nil;
  - `webViewWebContentProcessDidTerminate` → reload.
- `WebView: NSViewRepresentable` — returns the store's `webView` (the same instance every time).
- `MainView` — `NavigationSplitView`: sidebar `List(selection:)` with `Tool.main` and, in a separate section at the bottom, Models; detail by `EngineSupervisor.State`: `.ready` → `WebView`, else `EngineStatusView`. Selection ↔ page: a sidebar pick calls `show(_:)` unless it equals `route`; a `route` change updates the selection. Navigation title = the tool's title. Minimum window size 900×600.
- `EngineStatusView` copy, verbatim:
  - starting: "Starting Voice Studio…" / "The first start after an update can take a minute."
  - notSetUp: "Voice Studio’s engine isn’t set up." / "Run uv sync in \(path), then choose Try Again."
  - portTaken: "Another program is using port \(port)." / "Quit it, or choose another port in Settings, then choose Try Again."
  - otherEngine: "Voice Studio is already running on another port." / "Quit it, or set its port in Settings, then choose Try Again."
  - exited: "The engine stopped." · timedOut: "The engine didn’t start in time." · lost: "The engine stopped answering." — each with the log tail (monospaced, selectable, when there is one) and buttons "Try Again" and "Show Log" (reveals the log in Finder).
- `AppCommands`: a "Go" menu with the nine main tools on ⌘1–⌘9 and Models without a shortcut; "Reload Page" ⌘R in the View menu.

**Tests:**
- `navigationPolicy` — table: our origin (both hosts, paths, hash) allow; other port block; `https://example.com` user-activated → openInBrowser, not activated → block; `file:///Users/x/a.mp4` block; `blob:http://127.0.0.1:8765/…` allow; `about:blank` allow; `javascript:` block.
- `downloadDecisions` — `attachment; filename="dub.mp4"` → true; `inline` with a showable type → false; no disposition, unshowable → true.
- `suggestedNamesAreSafe` — `"../etc/x.wav"`, `"a:b.srt"`, `".hidden"`, `""`, a 300-byte name with `.mp4` (extension kept).
- `microphoneOnlyForUs` — 127.0.0.1/localhost on our port true; other port, other host false.
- `routeMessages` — `{"route":"dub"}` → `.dub`; `{"route":42}`, `{}` → ignored.
- `WebContractTests.pageSpeaksTheBridge` — reads app.js and style.css: `messageHandlers?.voiceStudio?.postMessage({ route: r })`, `window.voiceStudio = Object.freeze({ rememberDictation })`, `html.native .sidebar` and the native microphone sentence are present (the names native code relies on).
- Engine: `cd engine && uv run pytest -q` still passes (some tests read the page files).

**Verify:** `./build.sh test` and `node --check engine/voicestudio_engine/web/app.js` pass.

### Task 4: Dictate in any app — shortcut, recording, typing, menu bar, setup, settings

**Files:** create `mac/Kit/Dictate/*.swift`, `mac/Kit/UI/MenuBarContent.swift`, `DictateSetupView.swift`, `SettingsView.swift`; `mac/Tests/HotkeyTests.swift`, `WAVTests.swift`, `TypistTests.swift`, `SpacingTests.swift`, `SpeechClientTests.swift`, `DictationControllerTests.swift`; `AppModel` gains the controller; `VoiceStudioApp` adds the `MenuBarExtra`, the `Settings` scene and the `Window("Dictate in Any App", id: "dictate-setup")`.

**Interfaces — consumes:** `POST /api/stt?language=<code|auto>` with a 16-bit PCM mono 16 kHz WAV body (≤ 50 MB) → 200 `{"text","language","duration_s"}` (text already stripped of outer spaces); 409 `{"error":{"code":"busy","message"}}` while a file job or analysis runs (every Dub and Analyze & Clone stage); 400 `{"error":{"code","message"}}` (`bad_audio`, `model_missing`, …); 413 `file_too_large`; an unexpected engine failure is FastAPI's plain-text 500. `stt.languages` RPC → `[{"code","name"}]` (through `EngineRPC.call`, 30 s). `WebStore.rememberDictation(_:)`; `EngineSupervisor.port`.

**Interfaces — produces:**
- `enum HotkeyPreset: String, CaseIterable, Sendable { case fnSpace, rightOption, off }` with titles "Hold Fn + Space", "Hold Right Option", "Off"; UserDefaults key `dictate.hotkey`, default `fnSpace`.
- `struct HotkeyMachine` (pure): `init(preset:)`, `mutating func handle(_ input: KeyInput) -> (action: HotkeyAction, swallow: Bool)`; `enum KeyInput { case keyDown(code: Int64, flags: CGEventFlags, isRepeat: Bool), keyUp(code: Int64, flags: CGEventFlags), flagsChanged(code: Int64, flags: CGEventFlags) }`; `enum HotkeyAction { case none, start, stop, cancel }`. fnSpace: Space (49) down with `.maskSecondaryFn` → start, swallowed; repeats while active swallowed; Space up while active → stop, swallowed; Fn released while active → stop (not swallowed); any other key down while active → cancel (not swallowed). rightOption: keycode 61 with `.maskAlternate` → start; its release → stop; any key down while held → cancel (they are typing an Option character); nothing swallowed. off: always `(.none, false)`.
- `final class EventTap` — `init(machine:, onAction: @escaping @MainActor (HotkeyAction) -> Void)`; `func start() -> Bool` (false when Accessibility isn't granted or the tap can't be made); an active session tap at the head, for keyDown, keyUp and flagsChanged; its run-loop source goes on the main run loop in `.commonModes`; the C callback only runs `HotkeyMachine` and the marker check and hands actions to the main actor asynchronously (`DispatchQueue.main.async`), never starting the recorder inside the callback; re-enables itself on `tapDisabledByTimeout` / `tapDisabledByUserInput`; passes through untouched every event whose `eventSourceUserData` is `Typist.marker`; returns nil for swallowed events; `func stop()`.
- `protocol Recording: AnyObject { func start() throws; func stop() -> [Int16] }`; `final class Recorder: Recording` — a fresh `AVAudioEngine` per take (a reused one keeps a stale format after the input device changes); `start()` throws `RecorderError.noMicrophone` when the input format has 0 Hz or 0 channels (installing a tap on it raises an exception Swift can't catch); the input tap converts with `AVAudioConverter` to 16 kHz mono and stores Int16 (clamped), the buffer behind a `Mutex` (Synchronization).
- `enum WAV { static func encode(_ samples: [Int16], rate: Int = 16000) -> Data }` — 44-byte RIFF/WAVE PCM header, mono, 16-bit, little-endian.
- `enum DictateError: Error, Equatable { case busy, modelMissing(String), engine(code: String, message: String), engineDown, timedOut }`; `struct SpeechClient { static func transcribe(_ wav: Data, port: Int, language: String, session: URLSession) async throws(DictateError) -> String }` — Origin header, `Content-Type: audio/wav`, language percent-encoded, `timeoutInterval` 300 s (a long take may wait for Whisper to reload after a dub stage); 409 → `.busy`; 400 `model_missing` → `.modelMissing(message)`; other error JSON → `.engine(code, message)`; a non-2xx body without error JSON → `.engine(code: "internal", message: "That recording wasn’t transcribed.")`; `URLError.timedOut` → `.timedOut`; `cannotConnectToHost` / `networkConnectionLost` → `.engineDown`.
- `enum Typist`: `static let marker: Int64` (a fixed constant); `static func chunks(_ text: String, maxUTF16: Int = 20) -> [String]` — whole `Character`s only; a single grapheme longer than the limit is its own chunk; `static func type(_ text: String) async` — runs off the main thread (a detached task), so our own tap, on the main run loop, can pass the events while it types: per chunk a keyDown and keyUp `CGEvent` with `keyboardSetUnicodeString`, `eventSourceUserData = marker`, posted to `.cghidEventTap`, 1 ms apart; `static var secureInputActive: Bool` (`IsSecureEventInputEnabled()`, from Carbon's HIToolbox; true while any process — a focused password field, Terminal's Secure Keyboard Entry, the login window — holds Secure Event Input, and then no tap sees keys).
- `enum Spacing`: `static func needsSpace(before: Character?, first: Character, sameAppRecently: Bool) -> Bool` — with a character before the caret: true unless it is whitespace or an opening bracket or quote, or either it or `first` is Han, kana or hangul; with none known (nil): true only when `sameAppRecently` (the previous take was typed into the same frontmost app less than 2 minutes ago) and `first` isn't Han, kana or hangul; `static func characterBeforeCaret() -> Character?` — Accessibility: the system-wide element's focused element, its selected text range, then the string for the one character before it; nil whenever Accessibility can't say (no range, location 0, an app that doesn't answer).
- `enum Permissions`: `accessibilityGranted` (`AXIsProcessTrusted()`), `requestAccessibility()` (`AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary)` — the literal key, as the constant is a global var Swift 6 rejects), `microphone: AVAuthorizationStatus`, `requestMicrophone() async -> Bool`, `openAccessibilitySettings()` / `openMicrophoneSettings()` (`x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility` / `?Privacy_Microphone`).
- `@MainActor @Observable public final class DictationController` — `enum State: Equatable { case notSetUp, idle, recording, transcribing, notice(String) }`, `var lastText: String?`, `var canRetry: Bool` (a kept recording exists), `var secureInput: Bool`, `var preset`, `var language` (key `dictate.language`, default `auto`); injected: `recorder: Recording`, `transcribe: (Data, Int, String) async throws(DictateError) -> String`, `type: (String) async -> Void`, `secureInputActive: () -> Bool`, `characterBeforeCaret: () -> Character?`, `frontmostApp: () -> String?` (bundle id), `remember: (String) async -> Void`, `port: () -> Int?`, `micAllowed: () async -> Bool`, `clock`.
  - Take: start → microphone allowed? (no → notice) → recorder start (`noMicrophone` → notice) → `.recording`, auto-stop at 5 min; stop → fewer than 4,800 samples (0.3 s) → `.idle`, nothing sent; no port → notice, the take kept; `.transcribing` → text empty → notice; secure input now active → notice, `lastText` = text, nothing typed; else type (with a leading space when `Spacing.needsSpace` says so; history and `lastText` keep the text without it), remember, `lastText` = text, `.idle`; cancel → recorder stopped, samples dropped, `.idle`.
  - Kept take: on `.busy`, `.engineDown`, `.timedOut` or no port, the take's WAV is kept in memory (the last one only) and `canRetry` is true. `retry()` sends it again; success → remember, `lastText`, notice "Transcribed. Use Copy Last Dictation." (focus has moved on, so nothing is typed); the kept take is dropped on success or when a new take starts.
  - A notice returns to `.idle` after 4 s. `notSetUp` while Accessibility is missing or the preset is off; while not set up and the preset isn't off, it checks Accessibility every 2 s and starts the tap once granted. The same 2 s check (and opening the menu) refreshes `secureInput`.
- Notices, verbatim: microphone denied "Voice Studio can’t use the microphone. Allow it in System Settings › Privacy & Security › Microphone."; no microphone "Voice Studio can’t find a microphone."; no engine "Voice Studio’s engine isn’t running. Your recording is kept."; empty "No speech heard."; secure input during a take "That field doesn’t accept typing from other apps. Use Copy Last Dictation."; busy "Voice Studio is busy with a file. Your recording is kept: choose Transcribe Last Recording Again when it’s done."; timed out "Voice Studio took too long to answer. Your recording is kept."; model missing and other engine errors → the engine's message.
- `MenuBarContent` (`MenuBarExtra`, menu style): a status line — "Another app is protecting typing right now, so the shortcut can’t be heard." while `secureInput`; else "Hold Fn + Space to dictate in any app" (or the Right Option wording) / "Listening…" / "Transcribing…" / the notice / "Set up Dictate to use it in any app" — then "Copy Last Dictation" (disabled when nil), "Transcribe Last Recording Again" (only when `canRetry`), "Open Voice Studio", "Set Up Dictate…", "Settings…", "Quit Voice Studio" (⌘Q). "Open Voice Studio", "Set Up Dictate…" and "Settings…" each call `NSApp.activate()` before `openWindow(id:)` / `openSettings()` (a menu-bar menu doesn't activate its app); "Settings…" is a Button using `openSettings`, not a `SettingsLink`. Icon: `mic.slash` not set up, `mic` idle, `mic.fill` recording, `waveform` transcribing.
- `DictateSetupView` — verbatim intro: "Hold Fn + Space in any app, speak, and let go: Voice Studio types what you said where the cursor is. Your speech is turned into text on this Mac and never leaves it." Rows: Microphone (status, "Allow"), Accessibility ("Voice Studio needs Accessibility access to notice the shortcut and type for you. If Voice Studio is already on in the list, turn it off and on again.", status, "Open System Settings"), the shortcut picker. Opens by itself once, after the first successful engine start (key `dictate.setupShown`).
- `SettingsView` — General: engine folder (path, "Choose…"), port (1024–65535), note verbatim "Changes apply after Try Again or the next start. Dictate history and the open narration belong to the port: they come back when you return to it."; Dictate: shortcut, language (Automatic plus `stt.languages`, fetched with `EngineRPC.call` and a 30 s timeout when the pane opens; Automatic alone while it loads or when the engine isn't ready).
- App lifecycle (with `AppModel`): closing the window keeps the app running (`applicationShouldTerminateAfterLastWindowClosed` → false); clicking the Dock icon reopens it; Quit → `stopForQuit()` (an owned engine gets SIGTERM, up to 5 s) before the app exits (`applicationShouldTerminate` → `.terminateLater`, replying after the stop).

**Tests:**
- `HotkeyTests`: fnSpace start/stop swallowed; repeat swallowed; Fn released first → stop; other key → cancel; Space without Fn → `(.none, false)`; rightOption press/release; rightOption + a letter → cancel; off ignores all.
- `WAVTests.encodesHeader` — 3 samples → 50 bytes; `RIFF`, size 42, `WAVE`, `fmt `, PCM 1, channels 1, rate 16000, byte rate 32000, block align 2, bits 16, `data` 6, samples little-endian.
- `TypistTests`: 45 ASCII letters → 20/20/5; "👨‍👩‍👧‍👦" (11 UTF-16 units) never split; 30 CJK characters → 20/10; "é" as e + combining accent stays whole; concatenated chunks equal the input.
- `SpacingTests`: `secondTakeIsSpaced` ("." before, "H" first → true); `noSpaceAtStartOrAfterSpace` (nil and not recent → false; " " before → false; "(" before → false); `noSpaceForChinese` ("。" before, "你" first → false); `unknownCaretUsesRecentApp` (nil, recent → true).
- `SpeechClientTests` (its own `URLProtocol` subclass, `.serialized`): Origin and Content-Type set, `language` in the query, timeout 300 s; 200 → text; 409 → `.busy`; 400 `model_missing` → `.modelMissing`; 500 plain text → `.engine("internal", …)`; refused → `.engineDown`; timed out → `.timedOut`.
- `DictationControllerTests` (stubs): short take sends nothing; no port → notice, take kept; empty text → notice; secure input → nothing typed, `lastText` set; success → typed once (with the space rule applied), remembered once without the space, idle; `busyKeepsTheTakeForRetry` → `canRetry`, then `retry()` succeeds → remembered, not typed, notice; microphone denied → notice, recorder never started; no microphone → notice; cancel drops samples.

**Verify:** `./build.sh test` passes; `./build.sh` builds the Release app.

### Task 5: Wiring check and decisions draft

Compare, field by field, what native code sends and expects against the engine and the page: the ping request and NDJSON reply; `stt.languages`; `/api/stt` query, body, status codes and error shapes; `VS_PORT` / `VS_NO_BROWSER` / `VS_PARENT_PID`; the venv script path; the folders-lock path against `server.main`'s `VS_RENDERS_DIR` default; the `voiceStudio` handler name, the `{route}` message, the routes list, `rememberDictation`, the `native` class, the CSS rule and the microphone sentence; the Origin header everywhere native code posts. Fix mismatches on the native side unless the plan says otherwise. Run `cd engine && uv run pytest -q`, `node --check engine/voicestudio_engine/web/app.js`, `cd mac && ./build.sh test` and `./build.sh`. Draft `docs/plans/2026-12-24-voice-studio-mac-app-decisions.md`: what was built, rulings (where this plan was silent or wrong, with the cost if wrong), known limits, deferred checks.

## Deferred checks (the check batch)

1. Open the built app: the engine starts, the page fills the window (Models first on a Mac with no model, else Library), the sidebar and the page's own links stay in step, ⌘1–⌘9 and ⌘R work, dark mode.
2. Start the engine in a terminal first, then the app: it attaches; quit the app: the terminal engine keeps running. Change the port with the terminal engine still up: the "already running" screen.
3. Kill the engine while the app is open: the stopped screen, Try Again, the page reloads on the same route; an interrupted dub resumes.
4. `kill -9` the app: the engine it started exits within about 2 s; a terminal engine keeps running.
5. Another program on port 8765: the port screen; change the port in Settings, Try Again.
6. Every file picker (Transcribe, Analyze, Voice Library › Import voice, Voice Changer, Dub, Narrate import) and every export (save panel, Cancel, Replace → old file in the Trash, a multi-GB Dub MP4, Blob exports, an export that finishes while another app is in front).
7. The microphone inside the page: Dictate, Clone's recording, Voice Changer's recording (one macOS prompt, then no WebKit prompt); denied → the System Settings sentence.
8. Dictate anywhere: the setup window, the Accessibility grant, Fn + Space in TextEdit, Notes, Safari, Terminal and an Electron app; two takes into one field (spaced) and into Chinese text (not spaced); a password field (shortcut silent, the menu says why); emoji and Chinese text typed whole; Right Option; dictation during a dub (kept, then Transcribe Last Recording Again); native dictations in the page's history; the menu-bar states; a Mac with no microphone.
9. After a rebuild macOS asks for Microphone again and the old Accessibility entry stays on but doesn't work until switched off and on — confirm, and note it for the user.
10. Close the window: the menu bar keeps Dictate working, the Dock icon reopens the window, Quit stops an owned engine within 5 s.
11. VoiceOver and keyboard only: sidebar, status screens, setup window, Settings.
12. Idle memory of the app plus the engine.

## Not built here (release milestone)

Bundled Python and ffmpeg (ffmpeg's GPL parts need the user's licence call), Developer ID signing, notarization, DMG, Sparkle updates, a privacy and acceptable-use note in the app, notifications when a long job finishes, page zoom commands, a free-form shortcut recorder, a paste fallback for apps that drop typed characters.
