# Voice Studio — Mac app decisions

Plan: `2026-12-24-voice-studio-mac-app.md`. Built under the user's "implement first, check later": fast tests only. **The app was never launched.** No engine was started by the app, no browser was opened, no permission prompt (Microphone, Accessibility) was triggered, and no WebKit behaviour (page load, downloads, panels, microphone) has run yet. The checks at the end are deferred, not done.

Verified at commit time: Mac unit tests 80 passed, 0 failed, 0 skipped (`cd mac && ./build.sh test`, no compiler warnings); the Release build (`./build.sh`) produced `mac/build/Voice Studio.app`, and `codesign -dv` shows `flags=0x10002(adhoc,runtime)`. Its Resources hold `AppIcon.icns` and `Assets.car`. Its Info.plist has bundle id `com.voicestudio.mac`, `LSMinimumSystemVersion` 15.0, `VSEngineDir` pointing at this checkout's `engine`, and the verbatim microphone sentence. The engine's default suite passed with 906 passed and 48 skipped (`uv run pytest -q`, 180 s, run again just before committing, with the Mac tests and the Release build), and `node --check app.js` is OK.

Native code was compared field by field with the engine and the page:
- the ping request (`POST /api/rpc`, `{"method": "ping", "params": {}}`, JSON content type, Origin) against `rpc.handle` and the server's guard (Host and Origin must be `127.0.0.1:<port>` or `localhost:<port>`), and the NDJSON reply, whose last line is `{"id": null, "result": {"version"}}` or `{"error": {"code", "message"}}`;
- `stt.languages`, a sorted `[{code, name}]`;
- `/api/stt`: the `language` query, a 16-bit mono 16 kHz WAV body (the 44-byte header matches `wave`'s check), the 200 `{text, language, duration_s}`, 409 `busy`, 400 error JSON (`bad_audio`, `model_missing`, `bad_language`), 413 `file_too_large`, and FastAPI's plain-text 500;
- `VS_PORT`, `VS_NO_BROWSER=1` and `VS_PARENT_PID` (all digits) against `server.main`;
- the venv script path, `engine/.venv/bin/voicestudio` (present, executable, with a shebang to the venv's Python, so the engine's parent is the app itself and `watch_parent` sees the right pid);
- the folders lock, `<VS_RENDERS_DIR or ~/Library/Application Support/VoiceStudio/renders>/.engine.lock`, against `server.main`'s default;
- the `voiceStudio` handler name, the `{ route: r }` message (r is always one of the page's ten `ROUTES`), the sidebar order and titles against `index.html`, `window.voiceStudio = Object.freeze({ rememberDictation })` and its `callAsyncJavaScript` call in the page world, the `native` class added at document start, the `html.native` rules placed after the last narrow-window media query, and the native microphone sentence;
- the Origin header on every request native code sends (`EngineRPC.call` covers ping and `stt.languages`, and `SpeechClient` covers `/api/stt`; WebKit's own requests come from the page).

The wiring in `AppModel` and `VoiceStudioApp` was also checked:
- engine ready → the page loads or reloads, with or without a window;
- `engine.port` → the dictation controller;
- `rememberDictation` → `WebStore`;
- Quit → `stopForQuit()`;
- the setup window opens once after the first ready.

Everything matched, so nothing was changed at this step.

## What was built

- **Project:** `mac/project.yml` (XcodeGen) defines three targets:
  - `VoiceStudioKit`, a static library that holds every type;
  - `VoiceStudio`, the app: `@main`, the Info.plist and entitlements generated from project.yml, and the icon;
  - `VoiceStudioTests`, which links the library only and has no host app.

  `build.sh` makes a Release build and copies it to `mac/build/Voice Studio.app`; `./build.sh test` runs the tests and prints the counts. `tools/make-icon.swift` drew the committed AppIcon PNGs.
- **Engine lifecycle:**
  - `EngineConfig`: the engine folder from Settings or `VSEngineDir`, the port (1024–65535, else 8765), the command and environment, and the folders lock.
  - `EngineRPC`: `call`, `probe`, and one shared ephemeral session with no proxy and no cache.
  - `EngineProcess`: the log at `~/Library/Logs/VoiceStudio/engine.log`, set aside at 10 MB; stop sends SIGTERM, then SIGKILL after 5 s; the log tail covers this run only.
  - `FolderLock`.
  - `EngineSupervisor`: attach, launch, wait, watch every 5 s, restart, and stopForQuit.

  Engine side: `server.watch_parent(getppid, parent, server, sleep, exit)` runs from `main()` when `VS_PARENT_PID` is all digits, with two tests.
- **Window:**
  - `WebStore` owns the one `WKWebView` for the app's lifetime. It holds the `native` user script and the `voiceStudio` handler (through a weak proxy), and offers `open(port:)`, `load`, `reload`, `show`, and `rememberDictation`, which is queued until the page has loaded.
  - `WebCoordinator` handles:
    - navigation, decided by `WebPolicy`;
    - downloads: a save panel in Downloads with a safe name, and Replace moves the old file to the Trash;
    - open panels, as sheets;
    - the microphone, granted only to our origin and port;
    - `window.open`, under the browser rules;
    - a reload when the web content process dies.
  - `WebPolicy` (pure) and `WebView`.
  - `MainView`: a `NavigationSplitView` with the nine tools, Models in its own section, and the status screens.
  - `EngineStatusView`: verbatim copy, Try Again, and Show Log.
  - `AppCommands`: the Go menu (⌘1–⌘9, then Models) and Reload Page (⌘R).
- **Page (inert in a browser):**
  - `route()` posts `{ route: r }`;
  - `addDictation` is split, so `rememberDictation` updates the history alone and is exposed through a frozen `window.voiceStudio`;
  - `micProblem` gives the native System Settings sentence under `html.native`;
  - the `html.native` rules close style.css.
- **Dictate in any app:**
  - `Hotkey`: the presets and the pure machine.
  - `EventTap`: an active session tap on the main run loop that checks Accessibility first, so it never prompts.
  - `Recorder`: a fresh `AVAudioEngine` per take, converted to 16 kHz mono Int16.
  - `WAV` and `SpeechClient`.
  - `Typist`: Unicode key events in grapheme-safe chunks, carrying the marker.
  - `Spacing` and `Permissions`.
  - `DictationController`: the take, the kept take and its retry, notices, and the 2 s check.
  - `MenuBarContent`, `DictateSetupView`, and `SettingsView` (General and Dictate, with the `stt.languages` list).
- **Lifecycle:** an `AppDelegate` owns the `AppModel`.
  - Closing the last window keeps the app running.
  - A Dock click with no window open reopens the main window.
  - Quit replies `.terminateLater` and answers after `stopForQuit()`.
  - Scenes: the main `Window`, the "Dictate in Any App" window (not opened at launch), `Settings`, and a menu-style `MenuBarExtra`.

  `AppModel.init` starts the engine and reloads the page each time the engine becomes ready.

## Rulings (where the plan was silent or wrong — cost if wrong)

Project and engine:
1. `EngineSupervisor`'s init takes `port: @MainActor () -> Int` (a closure), and `command` takes the port, so Settings changes to the port or engine folder apply at Try Again or the next start — none; tests pass a constant closure.
2. `protocol EngineHandle: AnyObject, Sendable { stop(); logTail() }`. `EngineProcess` conforms, and `launch` returns `any EngineHandle`, so supervisor tests use a fake engine without spawning processes — a later change that needs `isRunning` through the supervisor must add it to the protocol.
3. Every injected supervisor closure is `@MainActor`: Swift 6 rejects sending non-Sendable closures stored on a main-actor class to nonisolated callees — none found.
4. `start()` runs once (a `started` flag); every later attempt goes through `restart()`, which is ignored while the state is `.starting`. A reopened window can't attach to our own engine as "not owned", and a double-click on Try Again does nothing — a caller expecting `start()` to retry must call `restart()`.
5. `EngineProcess.logTail()` returns only the lines this run wrote (the log offset at launch; `tail(_:lines:from:)`), so an old traceback never appears under "The engine stopped." — none.
6. Log rotation uses POSIX `rename()`, which replaces the previous `engine.1.log`. That file is the app's own log, not user data, and trashing 10 MB on every rotation would fill the Trash — a strict reading of "never hard-delete" would object.
7. `EngineConfig.foldersLock` honours `VS_RENDERS_DIR` from the app's own environment, as `server.main` does (the engine inherits it); otherwise it uses the default path — none in a normal Finder launch.
8. A launch that throws becomes `notSetUp`, with the engine folder taken as the executable's path minus `.venv/bin/voicestudio` (the plan's init has no engine-folder parameter) — the message names a wrong path if the script layout ever changes.
9. A `.slow` probe is retried at once, without a sleep, because it has already waited its 2 s timeout — about 6 s before `portTaken` instead of slightly longer.
10. `watch_parent` takes an extra `exit=os._exit` parameter; a stubbed sleep would otherwise kill pytest — none.
11. `test_no_parent_pid_no_watch` also checks that `VS_PARENT_PID=4242` does start the watch, so the "no watch" half can't pass vacuously; the `launch` fixture clears `VS_PARENT_PID` — none.
12. Tool symbols: books.vertical, person.crop.circle.badge.plus, waveform.badge.magnifyingglass, wand.and.stars, text.book.closed, film, mic, captions.bubble, person.wave.2, square.stack.3d.down.right. All are from SF Symbols 5 or earlier, but the test only runs on macOS 27 — an empty icon on macOS 15 if one is newer than thought.
13. Extra tests beyond the plan: `foldersLockIsTheEnginesLock`, `callReturnsTheLastResult`, `bigLogMovesAside`, `stopEndsAnEngineThatHonoursTerm` — about 1 s of test time.
14. `./build.sh test` prints the passed, failed and skipped counts from the xcresult, because `-quiet` prints nothing on success — none.

Window and page:

15. `WebStore.route` is `Tool?`, nil until the page's first `{route}` message (the plan says `Tool`). A non-optional default would flash Library in the sidebar before the page's first-visit rule picks Models — none.
16. `WebStore.open(port:)` was added. A first load passes no tool, the same port reloads, and a new port loads with the current route. `AppModel` calls it from a `withObservationTracking` loop on `engine.port`, so the page loads with no window open and never reloads just because the window reopened — none found.
17. The engine starts at the end of `AppModel.init`, not in a window's `.task`. Closing the window mid-start would cancel the task, and the start loop's 0.25 s sleeps would then return at once (a 60 s busy loop of probes) — `AppModel()` now has a side effect, so tests must never construct it (none do).
18. `show(_:)` does nothing when the tool equals `route`, so ⌘6 on `#/dub/<id>` keeps the job. Otherwise it sets `route` at once and runs JavaScript only once the page has finished loading; the page's next `{route}` corrects the sidebar — a sidebar pick made while the page is still loading is dropped, and the sidebar snaps back.
19. `127.0.0.1` or `localhost` on another port, or over https, is `.block` even when clicked; the page never links to another local service — none.
20. `routeMessages` tests a pure `WebPolicy.route(_:) -> Tool?`, and `WebStore.received` just applies it (a `WebStore` needs a live `WKWebView`) — none.
21. `safeFileName` drops `CharacterSet.controlCharacters` (Cc and Cf), which also removes bidi overrides (a spoofing risk) and zero-width joiners. An "extension" over 16 bytes counts as part of the name — an emoji ZWJ sequence in a file name comes apart into separate emoji.
22. `html.native body` also sets `grid-template-rows: none`. The 760 px rule sets `auto 1fr` rows, and at the 900 px minimum window with the sidebar open the web view is narrower than 760 px — none; the rule needs `html.native`.
23. Show Log appears only when `~/Library/Logs/VoiceStudio/engine.log` exists. An attached terminal engine has no app log, and Finder would select nothing — none.
24. `createWebViewWith` (target=_blank, `window.open`) opens only `.openInBrowser` URLs in the default browser; our own origin in a new window is ignored. The page has neither today — a future target=_blank link to our own page would do nothing.
25. A download failing with `NSURLErrorCancelled` shows no alert, since that is Cancel in the save panel. If moving the old file to the Trash fails, the app shows "The file couldn’t be saved." and cancels; it never overwrites — if WebKit reports Cancel with another code, an unneeded alert appears.
26. The "Added: …" announcement stays in `addDictation`; `rememberDictation` only updates the history, since a toast in a hidden page is noise — none.
27. The script message handler ignores messages from frames other than the main frame — none; the page has no frames.
28. `WebStore.messageHandler` and `nativeClassScript` are `nonisolated static let`, so the contract test ties the Swift handler name to app.js. `EngineStatusView.copy` is `nonisolated static` and returns plain Strings (a `LocalizedStringKey` would print the port as "8,765") — none.
29. Extra test: `statusCopyIsVerbatim`, which also checks that the port isn't digit-grouped — about 0 s.
30. Reload Page goes in the View menu via `CommandGroup(before: .sidebar)`; the Go menu is a `CommandMenu` built from `Tool.main.enumerated()` — none.

Dictate and lifecycle:

31. Hangul is left out of the no-space set. Only Han, kana, CJK symbols and punctuation (U+3000–303F) and full-width forms (U+FF00–FFEF) count, because Korean puts spaces between words; the plan's rule would join two Korean sentences — none realistic (test `koreanIsSpaced`).
32. CJK punctuation counts as unspaced, so "。" before "Hello" gets no space; full-width punctuation already carries its own spacing — "。Hello" where someone wanted a space.
33. Opening brackets and quotes are `( [ { " “ ‘ « ‹ ¿ ¡` and their full-width forms. Straight `'` and `<` are left out: `'` usually ends a possessive, and `<` is not a prose bracket — a take after a typed `'` gets a space.
34. The controller's init gains `accessibilityGranted`, `listen: (preset, onAction) -> (() -> Void)?` (returns how to stop the tap, or nil when it can't start) and `defaults`, so the tap, the grant and the defaults can be stubbed in tests — none.
35. A notice returns to the resting state: `.idle` when the shortcut is listening, `.notSetUp` otherwise (the plan says `.idle`). A retry notice could otherwise claim Dictate is set up — none.
36. Fn + Space with Command, Control or Option held is not the shortcut (Shift is allowed); those combinations belong to other apps — someone wanting Fn + Ctrl + Space gets nothing.
37. Right Option's press and release are read from its device bit 0x40 (`NX_DEVICERALTKEYMASK`), not `.maskAlternate`. A left Option held during the take keeps `.maskAlternate` set and would hide the release — a keyboard or driver that doesn't set device bits never starts a take (deferred check).
38. Missed key-ups heal: a fresh, non-repeat Fn + Space or Right Option press starts again even when the machine thinks a take is active. The 2 s check also ends a recording while Secure Event Input is on, because the tap can't hear the key-up then. That text is not typed; it goes to Copy Last Dictation — a take ends within 2 s of secure input turning on.
39. Every transport error except a timeout maps to `.engineDown`, so the take is kept (the plan lists only refused and connection lost); losing a recording costs more than a slightly generic message — a non-engine failure says the engine isn't running.
40. Any recorder start failure shows the no-microphone notice — a microphone held by another app shows a slightly wrong message.
41. When secure input is on at typing time, the text is not added to the page's history; only the notice and `lastText` are set, since the field may be a password — that dictation is missing from history.
42. The kept take is dropped only once a new recording actually starts, not when a start is refused (microphone denied, no microphone) — none.
43. A start while transcribing or typing is ignored, so two takes never race to type — the user waits about 1 s between takes.
44. `Typist` waits 1 ms after every event (key down and key up), uses a `.hidSystemState` source and sets `event.flags = []`, so a modifier still held can't turn dictated text into shortcuts — 2 ms per 20 UTF-16 units.
45. `stopwatch` in EngineSupervisor.swift is internal, not private, and is reused for the 2-minute same-app rule — none.
46. The `AppDelegate` (in `App/VoiceStudioApp.swift`) owns the `AppModel` instead of the App's `@State`, because the delegate needs it for Quit and Dock reopen — none; the model is still built once.
47. Dock reopen: `MainView` stores `openWindow(id: "main")` in `AppModel.openMainWindow` when it appears, and the delegate calls it when no window is visible; SwiftUI may not reopen a `Window` scene on its own — if SwiftUI also reopens it, nothing breaks (there is one main window).
48. The setup window's one-time opening lives in `MainView` (`onChange(of: engine.port, initial: true)` with `@AppStorage("dictate.setupShown")`), because opening a window needs `openWindow` from a view — if the main window is closed during the very first start, the setup window opens the next time the main window appears.
49. The setup window uses `.defaultLaunchBehavior(.suppressed)`, so only the main window opens at launch — none.
50. Settings: an out-of-range port shows "Use a port from 1024 to 65535." inline. It is still stored, and `EngineConfig` falls back to 8765 — none.
51. The language picker shows the saved code as an extra row while the list loads or the engine isn't ready, so the Picker never has an unmatched selection — a raw code like "fr" shows briefly.
52. The setup window's "Open System Settings" calls `requestAccessibility()` (adds the app to the list and shows macOS's prompt), then opens the Accessibility pane — two system windows appear at once (deferred check).
53. A second Quit while the engine is stopping returns `.terminateLater` without starting another stop — none.
54. The menu icon comes from a public `DictationController.menuSymbol` (in MenuBarContent.swift); a notice shows `mic` — none.
55. Extra tests: `presetTitles`, `aMissedKeyUpHealsOnTheNextPress`, `koreanIsSpaced`, `chunksJoinBackToTheInput`, `languageGoesInTheQuery`, `slowOrDownEngineKeepsTheTake`, `engineErrorsShowTheEnginesWords`, `notSetUpWithoutTheShortcut`, `languageIsSentAndKept` — well under 1 s.

Wiring check:

56. No mismatch was found in the comparison above, so no code changed at this step. A mismatch only a live engine shows (a header WebKit adds, a status that never occurs in tests) would surface at the first launch — deferred check 1.
57. No `NSAppTransportSecurity` key was added. Loopback IP literals and unqualified names like `localhost` should be exempt from App Transport Security’s default rules, and the plan's Info.plist lists no such key. If wrong, every probe fails with an ATS error, which `probe` reads as `.other`, so the very first launch says "Another program is using port 8765." The fix is `NSAppTransportSecurity: { NSAllowsLocalNetworking: true }` under the app's `info.properties` in project.yml. Confirmed: the first launch needed no key (deferred check 1).
58. A 403 from the engine's guard (wrong Host or Origin) reads as `.other` in the probe (the port screen) and as the engine's own words in Dictate. Every native request sets both headers, so this should never happen — a misleading screen if the guard's rules change.

## Known limits (left as they are for now)

- Personal build: the app runs `engine/.venv/bin/voicestudio` from this checkout (the path is baked in at build time). Moving or deleting the checkout, or its venv, gives the "isn’t set up" screen until Settings › Engine folder points at it again.
- Ad-hoc signing: macOS asks for the microphone again after each rebuild, and the old Accessibility switch stays on but doesn't work until it is turned off and on. Xcode also injects `com.apple.security.get-task-allow` into the Release signature; set `CODE_SIGN_INJECT_BASE_ENTITLEMENTS NO` before notarizing.
- The app's web view keeps its own storage, separate from Safari's and Chrome's. Dictate history and the open narration don't carry over from the browser page, and they belong to the port: changing it starts empty.
- The shortcut's event tap runs on the main run loop. While Dictate is set up, every keystroke on the Mac passes through the app's main thread, so a busy main thread (page load, a recorder start) can delay typing everywhere.
- Text is typed as Unicode key events. Apps that read the keycode instead of the string (some terminals and games) may type the wrong characters; a paste fallback is the upgrade.
- While Secure Event Input is on (a password field, Terminal's Secure Keyboard Entry), the shortcut can't be heard at all; a take that it interrupts ends within 2 s.
- A sidebar pick made while the page is still loading is dropped, not queued.
- The setup window opens by itself only from the main window, so it waits until the main window is shown.
- `AVAudioNode.installTap(onBus:bufferSize:format:block:)` is deprecated from macOS 27. There is no warning at deployment target 15; it needs replacing before the floor moves up.
- No bundled Python or ffmpeg, Developer ID signing, notarization, updates, notifications, page zoom, free-form shortcut recorder or paste fallback (the release milestone).

## Deferred checks (run in the check batch)

1. Open the built app (it confirms the ad-hoc hardened-runtime app can spawn the venv's Python, and that WKWebView and URLSession reach `http://127.0.0.1:<port>` without an ATS key, ruling 57):
   - the engine starts with VS_PARENT_PID and Homebrew's ffmpeg on PATH, and its log appears at `~/Library/Logs/VoiceStudio/engine.log`;
   - the page fills the detail area, with Models first on a Mac with no model, else Library;
   - the sidebar has no selection until the page reports;
   - the page's own sidebar stays hidden, including at the 900 px minimum window;
   - the sidebar, the page's links, the Go menu (⌘1–⌘9 and Models) and ⌘R stay in step; ⌘6 on `#/dub/<id>` keeps the job, and ⌘R keeps the hash;
   - dark mode.
   - **Run on 2026-12-24 and 2026-12-25, the parts with no screen:** the app spawns the venv's Python, and both WebKit and the app's own requests reach `http://127.0.0.1:<port>` with no App Transport Security key, so ruling 57 holds. The first launch, on 2026-12-24, was ready in 3 s. On 2026-12-25 the first launch after a fresh build answered ping 1.307 s after `open`: the log file at +0.924 s, the engine process at +1.035 s, uvicorn listening at +1.292 s, the page's `GET /` at +1.79 s, and its first five requests done by +1.965 s. Three later launches answered in 0.858, 1.026 and 0.846 s. The engine's parent was the app, its environment held `VS_PARENT_PID` (the app's pid), `VS_PORT` and `PYTHONUNBUFFERED=1`, it was its port's only listener, and its log began with its own pid, under the stand-in home the runs used. Not run: everything on screen (the page in the detail area, the sidebar, the Go menu, ⌘R, ⌘6 on a dub, dark mode, the 900 px window), ffmpeg on the engine's PATH, and the log at the real `~/Library/Logs`.
2. Start the engine in a terminal first, then the app: it attaches, and quitting the app (including ⌘Q from the menu-bar menu) leaves that engine running. With the terminal engine still up, change the port in Settings and choose Try Again: the "already running" screen.
   - **Run on 2026-12-24 and 2026-12-25:** the app attaches and leaves the engine running. On 2026-12-25 a terminal engine on 8796, with no `VS_PARENT_PID`, served the app's page 0.597 s after launch; the app started no engine and wrote no engine log. After a Quit (the app gone in 0.065 s), and after a `kill -9` of a second launch (0.013 s), the engine was alive 5 s later, answered ping, was still its port's only listener, and had logged no shutdown. Ctrl+C then stopped it: exit `130` after 0.135 s. Not run: ⌘Q from the menu-bar menu (Quit was sent by pid, as `NSRunningApplication.terminate()`), and the "already running" screen after a port change.
3. Kill the engine while the app is open: the stopped screen with the last log lines; Try Again starts a fresh engine and reloads the page on the same route; an interrupted dub resumes. Also check a hung engine (`kill -STOP`): it is "stopped answering" after about 15 s (three missed 5 s probes), never after one slow answer.
4. `kill -9` the app: the engine it started exits within about 2 s through `watch_parent`. A terminal engine with no `VS_PARENT_PID` keeps running.
   - **Run on 2026-12-24 and 2026-12-25:** the engine exits in under 1 s: 0.7 s on 2026-12-24. On 2026-12-25, with the app idle: the app was gone 0.021 s after `kill -9` and its WebKit processes by 0.024 s; the engine logged "Shutting down" at +0.667 s (`watch_parent` polls every second), finished at +0.764 s and exited at +0.854 s, freeing the port. A terminal engine kept running (check 2). The engine review found that with a stream open on a worker thread, an engine whose app is gone takes 10.91 s to exit, through `watch_parent`'s 10 s fallback (10.96 s before this pass), measured on the engine alone. Not run: `kill -9` of the app while a job runs.
5. Another program on port 8765: the port screen and no crash. Change the port in Settings, choose Try Again: the new port loads with the current tool.
   - **Run on 2026-12-24 and 2026-12-25:** no engine starts and nothing crashes. On 2026-12-25, with Python's `http.server` on 8797, the app probed it once (a `POST /api/rpc`, answered 501, at +0.209 s), then stayed up for 15 s without starting an engine or writing an engine log; the other server stayed its port's only listener and kept answering, and Quit took 0.079 s. Not run: the port screen itself, and a new port in Settings with Try Again.
6. Every file picker (Transcribe, Analyze, Voice Library › Import voice, Voice Changer, Dub, Narrate import) opens an `NSOpenPanel` as a sheet. Every export:
   - a Blob export (Transcribe's `.txt`; the page revokes the blob URL after 60 s, so check that a slow save panel still saves);
   - a server export with `content-disposition: attachment` (a multi-GB Dub MP4);
   - Cancel writes nothing and shows no alert (confirm WebKit reports it as `NSURLErrorCancelled`);
   - Replace puts the old file in the Trash;
   - an export that finishes while another app is in front, or with the window closed (the `panel.begin` path).
7. The microphone inside the page (Dictate, Clone's recording, Voice Changer's recording): one macOS prompt and no WebKit prompt. When denied, the page shows the System Settings sentence.
8. Navigation stays in Voice Studio: a file dropped outside a drop zone does nothing; a clicked external link opens in the default browser; a scripted navigation elsewhere is blocked. Killing the WebContent process reloads the page on the same route.
9. Dictate anywhere:
   - the setup window, then the Accessibility grant (picked up within 2 s);
   - Fn + Space in TextEdit, Notes, Safari, Terminal and an Electron app;
   - two takes into one field (spaced), into Chinese text (not spaced), and into Korean (spaced);
   - emoji and Chinese typed whole;
   - Right Option, including from an external keyboard (the 0x40 device bit, ruling 37);
   - a password field: the shortcut stays silent and the menu's status line says why; secure input coming on mid-take ends the take within 2 s, types nothing, and keeps the text for Copy Last Dictation;
   - a take under 0.3 s is ignored;
   - dictation during a dub: the take is kept, then Transcribe Last Recording Again works;
   - native dictations appear in the page's Dictate history, including one made while the page is still loading.
10. The menu-bar icon (`mic.slash`, `mic`, `mic.fill`, `waveform`) and its status line in each state. The icon is read in the App's body, so confirm it updates. Also confirm whether the menu content's `.onAppear` fires each time the menu opens (the secure-input line); the 2 s check covers it if not.
11. The Globe/Fn key: after Fn + Space, does releasing Fn still trigger macOS's "Press Globe key to" action (emoji picker, input source change), even though the tap swallowed Space?
12. Microphone for Dictate: the first take asks for permission and is abandoned when the key goes up; a denied microphone shows the notice; a Mac with no microphone shows the notice and doesn't crash.
13. Accessibility:
    - the setup window's "Open System Settings" (macOS's prompt and the pane open at once, ruling 52);
    - turning the grant off switches the menu to "Set up Dictate to use it in any app";
    - after a rebuild, macOS asks for the microphone again and the old Accessibility entry must be switched off and on. Confirm this and tell the user.
14. Lifecycle:
    - closing the window keeps the app and Dictate running;
    - closing it while the engine is starting still starts the engine, and reopening shows the page without reloading it;
    - the Dock icon reopens the main window (the captured `openWindow` must still work after its view is gone);
    - Quit stops an owned engine within 5 s (SIGTERM lets uvicorn shut down);
    - an attached terminal engine keeps running.
    - **Run on 2026-12-24 and 2026-12-25, Quit and an attached engine:** Quit stops an owned engine well inside 5 s: under 1 s on 2026-12-24. On 2026-12-25, idle: the engine was gone 0.262 s after Quit ("Shutting down" at +0.151 s, "Finished server process" at +0.267 s), and the app at 0.370 s. In the middle of a file transcription (a 10-minute WAV, Quit right after the first progress line, twice): "Shutting down" at +0.15 to +0.17 s, then the server's own 2 s grace ran out ("timeout graceful shutdown exceeded" at +2.26 and +2.27 s) and the engine finished by itself, gone at +2.293 and +2.303 s, the app at +2.375 and +2.406 s, so the app's SIGKILL at 5 s never came. The stream ended with no final line, and each run left the upload in the temp folder (fixed since: M2's polish pass). A dub running at Quit is still counted a restart at the next start (M7's polish pass). An attached terminal engine keeps running (check 2). Not run: closing the window, closing it during a start, the Dock reopen, and Quit while the page runs a job or holds an unsaved Dub edit.
15. The setup window opens by itself once, after the first engine start. In Settings: Choose… sets the engine folder; the port field; the language list loads (the first `stt.languages` call takes about 2 s).
16. Typing latency: with Dictate set up, typing in other apps feels normal while the app is busy (page load, a recorder start).
17. Apps that read the keycode instead of the Unicode string (some terminals and games), and typing while a modifier is still held.
18. VoiceOver and keyboard only: sidebar rows, status screens (Try Again as the default button, Show Log), the setup window, and Settings.
19. The SF Symbols render on macOS 15 (`symbolsExist` only ran on macOS 27).
20. Idle memory of the app plus the engine.
    - **Run on 2026-12-25, the window hidden:** about 153 MB of physical footprint in all, 60 s after the page's last load request with nothing running: the app 50.5 MB (RSS 125.0), the page's WebContent process 29.9 (57.3), the engine 54.0 (70.1), WebKit's GPU process 11.5 (28.9) and its Networking process 7.0 (22.1). The engine saw 11 requests in that minute, likely the app's 5 s check. A shown window's drawing memory isn't in these. While transcribing (check 14), the engine's footprint was 3,159 MB (RSS 337 and 493 MB in the two runs).

## Check batch results (2026-12-24)

- **Fix (low): Dub text typed just before Quit was lost.** Quit fires no `pagehide`, so translations and names typed in the 800 ms before it were never sent, and an owned engine was stopped without them (M7's `pagehide` save is for a reload or a closed tab). On Quit the app now runs `WebStore.beforeQuit()` before `stopForQuit()`. It calls the page's `beforeQuit()` through the bridge, now `window.voiceStudio = Object.freeze({ rememberDictation, beforeQuit })`, and waits for it, 2 s at most; on a page from before this change the call does nothing. The page sends what is pending with `duFlush()`, after the saves already on their way and not kept alive. `waitAtMost` ends the wait at whichever ends first, the call or the deadline: both finish one `AsyncStream`, whose `finish()` does nothing after the first time. A call that hangs is left running, since a page's script can't be cancelled. The double-Quit guard (ruling 53) is unchanged. Dub's 800 ms save is the page's only delayed save to the engine, so Dub is the only typed state Quit could lose.
  - **Tests:** `WaitAtMostTests` (`quickCallReturnsAtOnce`, `hungCallReturnsAtTheDeadline` and `lateEndAfterTheDeadlineChangesNothing`, under a 1-minute limit); `quitSavesAfterTheSavesOnTheirWay` and `quitSaveIsNotKeptAlive`, which run `app.js` from `duFlush` to `beforeQuit` in JavaScriptCore with `dub.edit` stubbed; and `pageSpeaksTheBridge`, which now reads the bridge and function names out of `WebStore.beforeQuitScript`. Seen failing first: with a plain `await work()`, the hung and late-end tests hit the 1-minute limit, and an unguarded `CheckedContinuation` crashed xctest in the late-end test on its second resume. The first version of the page's save failed both JavaScriptCore tests ("A | C kept alive": Quit's save went ahead of B; "typed kept alive"), and the bridge test failed until the page exported `beforeQuit`. Mac suite: 85 passed, 0 failed, 0 skipped (80 before). `node --check app.js` and the engine's fast suite (965 passed, 50 skipped) pass.
  - **End to end, in the Release build.** An engine on port 8794 served a copy of the page with a test script that typed into Dub line 1 every 300 ms, on a Worker's clock (the app's window was hidden, and a hidden window's page timers fire about once a second), and the app attached to it. Quit came as an Apple event 14 ms after the last key; `dub.edit` reached the engine 41 ms later, the app exited 0.067 s after Quit, and line 1 read the last value typed. With HEAD's app and page: no request after Quit, exit in 0.057 s, and line 1 unchanged. With an engine the app started itself (on the first version of the page's save, under a separate home folder): line 1 was saved, then the engine shut down, and the app exited 0.336 s after Quit. HEAD's build began stopping that engine 115 ms after Quit, with no save, and exited in 0.290 s.
  - **How long Quit takes:** as long as the page's save, which the app waits for 2 s at most. 0.067 s with an attached engine (0.057 s before), and 0.336 s with an owned one on the first version (0.290 s before). When the save doesn't end, Quit took 2.17–2.21 s on the first version: a page that never answers, or a `dub.edit` held 6 s, which still landed on the attached engine. In a test web view with saves slowed to 0.9 s, the final page's `beforeQuit` returned at the bound, 2.11 s. By the code, the worst case with an owned engine is now 2 s plus `stopForQuit`'s 7 s.
  - **The wait, checked against real WebKit** in a harness built from the app's own `WebStore` sources, on the first version (the Swift side's behaviour is unchanged since): a quick save took 0.008 s, nothing pending 0.001 s, a `beforeQuit` that rejects 0.003 s and one that throws 0.001 s, a page that never answers 2.010 s, a page that navigates mid-call 0.373 s, a web content process killed mid-call 0.324 s, and a page still loading 0.000 s. A 10 ms main-actor ticker ran 165 times during the 2.010 s wait, so the main actor stays free. In a web view in no window, its page suspended for 30 s, the save still ran 3 ms after the call, which returned in 0.019 s. In the real app, a second Quit 0.505 s after the first, with a page that never answers, exited once after 2.194 s, with no crash report. Clean Debug test and Release builds gave no Swift warnings.
- **Ruling: Quit's save waits its turn and isn't kept alive.** The first version sent the pending edit at once, in a keepalive request, beside any save on its way, and the review found two ways that lost text. WebKit refuses a keepalive body over 64 KB (22 full lines of Chinese, for example, or a batch that grew while saves failed): a 75,445-byte batch never reached the engine, `beforeQuit` returned in 0.004 s, and the page blamed the engine. And with `dub.edit` slowed to 0.9 s, a save queued behind one in flight landed after Quit's and put back older text on the same line. `beforeQuit()` now returns `duFlush()`. Checked again through `WebStore.beforeQuit` in real WebKit: the 75,445-byte batch saved in 0.019 s, a 60,295-byte one in 0.011 s and a small one in 0.016 s; with nothing pending it returned in 0.000 s and sent nothing; and with 0.9 s saves A, B and C landed in that order. — Cost if wrong: when the saves before it take over 2 s in all, the app quits before its own save lands, and the last keys can be lost (with 0.9 s saves, A and B landed within the bound and C after it). Saves normally take 11 to 19 ms. And a redraw that threw inside `duVoice` would leave the chain rejected and skip Quit's save with every later one, a risk the page's own saves already had.
- **Ruling: the 2 s bound lives in `WebStore.beforeQuit`,** on `ContinuousClock`; `waitAtMost` stays internal, and the `AppDelegate` change is one line. — Cost if wrong: the bound and the clock can't be injected at the `WebStore` level, so only `waitAtMost` is unit-tested, with fake clocks.
- **Ruling: Quit's call lives in one constant, `WebStore.beforeQuitScript`,** and `pageSpeaksTheBridge` checks that the page's bridge names what it calls. Before, a rename on either side would have passed every test and quietly stopped the save, since the call's `?.()`, which older pages need, then does nothing. — Cost if wrong: if the call's shape changes (no `?.` form), the test's `#require` on its pattern fails loudly, which is intended.
- **Ruling: `TestClock` and `until()` are shared:** they are no longer `private` in `EngineSupervisorTests.swift`, and `WaitAtMostTests` reuses them. — Cost if wrong: two test helpers become module-wide names in the test target.
- **Known limits:**
  - A page still loading at Quit isn't waited for. In the review, a reloading page's `pagehide` save reached the engine 9 ms after Quit's call; with an owned engine that save races the SIGTERM, and uvicorn finishes the requests it has already accepted.
  - The `pagehide` save of a reload or a closed tab (M7) is still kept alive, so more than 64 KB of pending Dub edits is refused there. Closed 2026-12-25: over 60,000 bytes they wait in the page's storage for the next load; see the polish pass below.
  - `rememberDictation`'s Swift call isn't tied to the page's names the way Quit's now is. Closed 2026-12-25: `pageSpeaksTheBridge` checks it now; see the polish pass below.
- **Not checked:**
  - Quit with the window closed in the real app, which needs UI scripting; the web view in no window stood in for it.
  - An owned engine with the final page's save: the owned runs used the first version.
  - A double Quit with an owned engine, and Quit at logout or shutdown, or by sudden or automatic termination.
- Data: `~/.voicestudio-spike/checks-2026-12-24/mac-quit/` (the review's in `review/`) and `~/.voicestudio-spike/checks-2026-12-24/fix-findings/mac-quit/`.

## Polish pass (2026-12-25)

- **How the deferred checks were run on 2026-12-25.** `./build.sh` built the Release app (exit 0, 9.93 s) with this pass's `WebStore.swift` change in it. Every launch was `open -g -j -n`, with a stand-in home (`CFFIXED_USER_HOME`), its own voices, renders and trash folders, the real models folder, and the arguments `-engine.port <port> -dictate.hotkey off -dictate.setupShown <true/>`. Those live in the argument domain only, so nothing was saved, and neither the shortcut nor the setup window came up. Every launch was hidden and never in front, and nothing was looked at on screen; ports 8795–8798. No new crash report appeared in any check, and the owner's preferences, web data and engine log were unchanged. Still open: checks 3, 6–13 and 15–19, and the on-screen parts of 1, 2, 5 and 14. Data: `~/.voicestudio-spike/checks-2026-12-25/mac/`.
- **Fix (low): `rememberDictation`'s call is tied to the page's names.** `WebStore.rememberDictationScript` holds the call, `window.<messageHandler>?.rememberDictation(text)`, and `rememberDictation` runs it. `pageSpeaksTheBridge` reads the bridge and function names out of it, as out of `beforeQuitScript`, checks the bridge against `WebStore.messageHandler`, and checks that `app.js` freezes `window.<bridge> = Object.freeze({ <rememberDictation>, <beforeQuit> })` with those names. Seen failing first: a compile error (no `rememberDictationScript`), then, with the Swift side renamed to `rememberDictations` by hand, 89 of 90 passed and `pageSpeaksTheBridge` failed.
- **Closed: the `pagehide` save's 64 KB limit.** A reload or a closed tab with more than 60,000 bytes of pending Dub edits now keeps them in the page's storage and sends them when a page next loads from it (M7's polish pass). In the app that storage is the web view's own: a big leave there is sent at the app's next page load, and one left in a browser only by that browser. Quit's own save is unchanged: it waits its turn and isn't kept alive, so the limit never applied to it.
- **Not checked:**
  - What the window shows, in any check: every launch was hidden. The idle memory leaves out a shown window's drawing.
  - A Finder or Dock launch with the real home folder: the owned engine logged under the stand-in home.
  - Dictate: the shortcut was off; the microphone, Accessibility and the event tap were never exercised.
  - `kill -9` of the app, or Ctrl+C of a terminal engine, while a transcription streams; and Quit while the page runs a job or holds an unsaved Dub edit (the transcription was started from outside the page).
  - The page's changes in the app's web view: the Models reflow, the focus moves and the Dub stash ran in Chrome only.
  - Repeats: one sample per check, two for Quit mid-transcription, with a load average of 2.1–3.5 from other work.
- **Test runs:** Mac unit tests 92 passed, 0 failed, 0 skipped (85 at the start of the pass; the 7 new ones, in `WebContractTests`, are six Dub save tests and the size test).
