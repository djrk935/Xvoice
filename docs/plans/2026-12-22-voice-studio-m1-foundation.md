# Voice Studio — Milestone 1 (Foundation) Implementation Plan

**Goal:** A signed, notarized, auto-updating Mac app that launches its bundled Python engine, downloads models with progress, and manages a Voice Library (import a voice from an audio file, preview, rename, delete).

**Architecture:** SwiftUI app talks to a bundled Python engine process over newline-delimited JSON on stdin/stdout. The engine owns model downloads (Hugging Face Hub) into Application Support; Swift owns the UI, the Voice Library on disk, and audio import. Later milestones add inference methods to the same engine.

**Tech Stack:** Swift 6, SwiftUI, Swift Testing, XcodeGen, Sparkle 2 (SPM) · Python 3.12 (python-build-standalone), uv, huggingface_hub, pytest.

**Spec:** `docs/specs/2026-12-22-voice-studio-design.md`

## Global Constraints

- macOS 15+ deployment target, Apple Silicon (arm64) only.
- No network access except explicit model downloads and Sparkle update checks; no telemetry.
- User never installs Python/Homebrew/anything: the shipped app is self-contained.
- Bundle ID is fixed from Task 3 onward: `PRODUCT_BUNDLE_IDENTIFIER` value confirmed by the user before Task 3 (placeholder `com.voicestudio.mac`).
- Models live in `~/Library/Application Support/VoiceStudio/models`; voices in `~/Library/Application Support/VoiceStudio/voices`.
- A voice = folder `<uuid>/` with `voice.json` + `reference.wav` (24 kHz mono 16-bit PCM).
- Every model in the manifest must have a permissive licence recorded in the manifest (`license` field); release script refuses to build if any entry is `"UNVERIFIED"`.
- Commits are authored by the repo's configured git user; no AI co-author trailer.

## Review Focus

1. **Network off after download** — `models.list` and app launch must work with no network; engine sets `HF_HUB_OFFLINE=1` except inside `models.download`. (Task 2 test `test_list_works_offline`.)
2. **Download interrupted** (quit, network drop) — a partial download must never show as installed and must resume on retry. (Task 2 test `test_partial_download_not_installed`.)
3. **Engine dies mid-call** — pending calls throw `EngineError.terminated`, the UI shows an error, and the next call relaunches the engine. (Task 3 test `engineCrashFailsPendingAndRestarts`.)
4. **Odd voice names** — slashes, emoji, empty, duplicates: names are free text, folders are UUIDs; empty name rejected. (Task 4 test `namesAreFreeTextFoldersAreUUIDs`.)
5. **Damaged library folder** — missing/corrupt `voice.json` or missing `reference.wav` is skipped, not a crash. (Task 4 test `damagedVoiceFoldersAreSkipped`.)

---

## File Structure

```
project.yml                         XcodeGen spec (app + test targets, Sparkle SPM)
App/
  VoiceStudioApp.swift              @main, window + Settings scene, Sparkle updater
  Engine/EngineClient.swift         process launch, JSON-RPC, events, crash handling
  Engine/EngineLocator.swift        bundled vs dev engine command
  Models/ModelStore.swift           @Observable wrapper over models.list/download
  Library/Voice.swift               Voice, VoiceSource, ConsentRecord
  Library/VoiceLibrary.swift        disk CRUD
  Library/AudioImport.swift         any audio → reference.wav
  UI/Sidebar.swift                  Tool enum + NavigationSplitView
  UI/ModelsView.swift               download screen
  UI/LibraryView.swift              grid, import sheet, preview, rename, delete
  UI/ComingSoonView.swift
  Info.plist, VoiceStudio.entitlements
AppTests/                           Swift Testing
engine/
  pyproject.toml, uv.lock
  voicestudio_engine/__main__.py    stdio loop
  voicestudio_engine/rpc.py         dispatch, errors, event emit
  voicestudio_engine/models.py      manifest + list/download
  tests/
scripts/
  bundle_python.sh                  build Resources/python
  release.sh                        sign, notarize, DMG, appcast
```

---

### Task 1: Engine RPC loop

**Files:**
- Create: `engine/pyproject.toml`, `engine/voicestudio_engine/__init__.py`, `__main__.py`, `rpc.py`, `.gitignore`
- Test: `engine/tests/test_rpc.py`

**Interfaces:**
- Produces (wire protocol, one JSON object per line, UTF-8):
  - request `{"id": "<str>", "method": "<str>", "params": {...}}`
  - success `{"id": "<str>", "result": <any>}`
  - failure `{"id": "<str>", "error": {"code": "<str>", "message": "<str>"}}` — codes: `unknown_method`, `bad_params`, `internal`
  - event `{"event": "progress", "id": "<request id>", "fraction": <0..1>, "message": "<str>"}`
  - `ping` → `{"version": "<engine version>"}`
- Produces (Python): `rpc.register(name: str)` decorator; handlers are `def handler(params: dict, emit: Callable[[float, str], None]) -> Any`.

- [ ] **Step 1:** `git init` at repo root; `uv init --package engine` (Python 3.12); add pytest as dev dependency.
- [ ] **Step 2: Write the failing tests** — spawn `python -m voicestudio_engine` as a subprocess:
  - `test_ping`: send `{"id":"1","method":"ping","params":{}}` → `{"id":"1","result":{"version":"0.1.0"}}`
  - `test_unknown_method`: → `error.code == "unknown_method"`
  - `test_malformed_line_does_not_kill_engine`: send `not json\n` then a ping → ping still answered (malformed line gets `{"id": null, "error": {"code": "bad_params", ...}}`)
  - `test_handler_exception_is_internal_error`: register a test handler that raises → `error.code == "internal"`, engine still alive.
- [ ] **Step 3:** Run `cd engine && uv run pytest -v` → FAIL.
- [ ] **Step 4:** Implement the loop: read stdin line by line; dispatch; write each response/event with `flush()`. Requests run on a thread pool so a long download doesn't block `ping`; stdout writes are guarded by one lock. All logging to stderr only.
- [ ] **Step 5:** Run tests → PASS.
- [ ] **Step 6:** Commit `engine: stdio JSON-RPC loop with ping`.

### Task 2: Model manifest, list, download

**Files:**
- Create: `engine/voicestudio_engine/models.py`
- Test: `engine/tests/test_models.py`

**Interfaces:**
- Consumes: `rpc.register`.
- Produces:
  - Env `VS_MODELS_DIR` (absolute path; required — engine exits with code 2 if unset).
  - `MANIFEST: dict[str, ModelSpec]`, `ModelSpec(repo: str, revision: str, feature: str, approx_bytes: int, license: str)`. M1 entries: `whisper-large-v3-turbo` → `mlx-community/whisper-large-v3-turbo` (feature `stt`); `chatterbox-multilingual` → `ResembleAI/chatterbox` (feature `tts`). `revision` = the commit SHA current at implementation time; `license` = verified licence of the weights, or `"UNVERIFIED"`.
  - `models.list` → `[{"id", "feature", "approx_bytes", "license", "installed": bool}]`
  - `models.download {"id"}` → emits progress events, returns `{"path": "<dir>"}`; error code `unknown_model` for bad id, `download_failed` on network error.
  - Installed ⇔ `<VS_MODELS_DIR>/<id>/.complete` exists. Download goes into `<id>/` via `snapshot_download(local_dir=..., revision=...)`, writes `.complete` last.

- [ ] **Step 1: Write the failing tests** (monkeypatch `snapshot_download` with a fake that writes a file and calls the progress callback):
  - `test_list_reports_not_installed_initially`
  - `test_download_emits_progress_and_marks_complete` — at least one progress event with `0 < fraction <= 1`; `installed` true afterwards.
  - `test_partial_download_not_installed` — fake raises midway → `error.code == "download_failed"`, `installed` false, no `.complete`; second call with a working fake succeeds.
  - `test_list_works_offline` — `os.environ["HF_HUB_OFFLINE"] == "1"` inside `models.list`; list never imports network code paths.
  - `test_unknown_model`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Progress: wrap `huggingface_hub` tqdm via `tqdm_class` to emit `fraction = downloaded / approx_bytes` capped at 0.99 until `.complete`, then 1.0. Set `HF_HUB_OFFLINE=0` only for the duration of a download.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `engine: model manifest with resumable downloads`.

### Task 3: Xcode project + EngineClient

**Files:**
- Create: `project.yml`, `App/VoiceStudioApp.swift` (empty window for now), `App/Engine/EngineClient.swift`, `App/Engine/EngineLocator.swift`, `App/Info.plist`, `App/VoiceStudio.entitlements`
- Test: `AppTests/EngineClientTests.swift`

**Interfaces:**
- Consumes: wire protocol from Task 1.
- Produces:
  - `struct EngineCommand { let executable: URL; let arguments: [String]; let environment: [String: String] }`
  - `enum EngineLocator { static func command(modelsDir: URL) -> EngineCommand }` — if `Bundle.main` contains `Resources/python/bin/python3` use it with `-m voicestudio_engine`; else dev mode: `uv run --project <repo>/engine python -m voicestudio_engine` with repo path from env `VS_ENGINE_DEV_DIR`.
  - `actor EngineClient`:
    - `init(command: EngineCommand)`
    - `func call<R: Decodable>(_ method: String, params: some Encodable, as: R.Type, progress: (@Sendable (Double, String) -> Void)? = nil) async throws -> R`
    - `func shutdown()`
  - `enum EngineError: Error { case terminated, remote(code: String, message: String), decoding(String) }`
- Launches lazily on first call; if the process exits, every pending call throws `.terminated` and the next call relaunches.

- [ ] **Step 1:** `brew install xcodegen` (dev only). Write `project.yml`: app target `VoiceStudio` (macOS 15.0, arm64, bundle ID per Global Constraints, hardened runtime on), test target `AppTests`, SPM `Sparkle` 2.x. Entitlements: `com.apple.security.device.audio-input = true`. Info.plist: `NSMicrophoneUsageDescription` = "Voice Studio uses the microphone to record your voice. Audio never leaves your Mac." Run `xcodegen` → project builds.
- [ ] **Step 2: Write the failing tests** (dev-mode engine via `VS_ENGINE_DEV_DIR`, temp models dir):
  - `pingReturnsVersion` — `version == "0.1.0"`
  - `remoteErrorSurfaces` — unknown method throws `.remote(code: "unknown_method", _)`
  - `progressEventsReachCallback` — call a test-only engine method `debug.progress` (registered only when env `VS_ENGINE_DEBUG=1`) that emits 3 events → callback invoked 3 times in order.
  - `engineCrashFailsPendingAndRestarts` — start `debug.sleep {"seconds": 5}`, call `debug.exit` → the sleep call throws `.terminated`; a following `ping` succeeds.
  - `concurrentCallsMatchById` — 20 concurrent pings all return.
- [ ] **Step 3:** Add `debug.progress`, `debug.sleep`, `debug.exit` handlers to the engine behind `VS_ENGINE_DEBUG`. Run `xcodebuild test -scheme VoiceStudio` → FAIL.
- [ ] **Step 4:** Implement with `Process` + `Pipe`; read stdout with `FileHandle.bytes.lines`; pending calls in `[String: CheckedContinuation]` keyed by UUID string ids; `terminationHandler` fails all pending. Forward engine stderr to `os.Logger(subsystem: bundleID, category: "engine")`.
- [ ] **Step 5:** Run → PASS.
- [ ] **Step 6:** Commit `app: Xcode project and engine client`.

### Task 4: Voice Library + audio import

**Files:**
- Create: `App/Library/Voice.swift`, `VoiceLibrary.swift`, `AudioImport.swift`
- Test: `AppTests/VoiceLibraryTests.swift`, `AppTests/AudioImportTests.swift`, fixtures `AppTests/Fixtures/speech_12s.m4a`, `tone_5s.wav`, `speech_45s.mp3` (generate with `say -o` + `afconvert`; commit them)

**Interfaces:**
- Produces:
  - `enum VoiceSource: String, Codable { case recorded, uploaded, designed, imported }`
  - `struct ConsentRecord: Codable, Equatable { enum Kind: String, Codable { case spokenPhrase, attestation }; let kind: Kind; let text: String; let date: Date }`
  - `struct Voice: Codable, Identifiable, Equatable { let id: UUID; var name: String; let source: VoiceSource; var languages: [String]; let createdAt: Date; let consent: ConsentRecord; var referenceURL: URL /* not encoded; set on load */ }`
  - `final class VoiceLibrary` (`@MainActor @Observable`):
    - `init(root: URL)`, `private(set) var voices: [Voice]` (sorted by `createdAt` desc)
    - `func reload()`
    - `func add(name: String, source: VoiceSource, languages: [String], consent: ConsentRecord, audio: URL) async throws -> Voice`
    - `func rename(_ id: UUID, to: String) throws`
    - `func delete(_ id: UUID) throws` — moves folder to Trash (`FileManager.trashItem`), never hard-deletes.
  - `enum LibraryError: Error { case emptyName, tooShort(seconds: Double), unreadableAudio }`
  - `enum AudioImport { static func makeReference(from: URL, to: URL) async throws -> Double /* seconds kept */ }` — decode any AVFoundation-readable file, mix to mono, resample to 24 kHz, 16-bit PCM WAV. Reject < 10 s (`tooShort`); keep the first 30 s if longer.
- [ ] **Step 1: Write the failing tests:**
  - `importConvertsTo24kMono` — `speech_12s.m4a` → output `AVAudioFile` has sampleRate 24000, 1 channel; returns ≈12.
  - `importRejectsUnder10s` — `tone_5s.wav` throws `.tooShort`.
  - `importTrimsTo30s` — `speech_45s.mp3` → returns 30.
  - `importRejectsNonAudio` — a `.txt` file throws `.unreadableAudio`.
  - `addThenReloadRoundTrips` — new `VoiceLibrary` on same root sees the voice with equal fields.
  - `namesAreFreeTextFoldersAreUUIDs` — names `"a/b"`, `"🎙️ Mom"`, two `"Narrator"` all save; folder names are UUIDs; `""` and `"   "` throw `.emptyName`.
  - `damagedVoiceFoldersAreSkipped` — folder with corrupt JSON, folder without `reference.wav`, stray file in root → `voices` contains only the valid voice.
  - `deleteMovesToTrash` — folder gone from root after delete.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. `add` writes into `<root>/.tmp-<uuid>/` then renames to `<root>/<uuid>/` so a crash never leaves a half voice.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `app: voice library and audio import`.

### Task 5: App shell, Models screen, Library screen

**Files:**
- Create: `App/UI/Sidebar.swift`, `ModelsView.swift`, `LibraryView.swift`, `ComingSoonView.swift`, `App/Models/ModelStore.swift`
- Modify: `App/VoiceStudioApp.swift`
- Test: `AppTests/ModelStoreTests.swift`

**Interfaces:**
- Consumes: `EngineClient`, `EngineLocator`, `VoiceLibrary`, `AudioImport`.
- Produces:
  - `enum Tool: String, CaseIterable, Identifiable { case library, clone, analyze, design, narrate, dub, dictate, transcribe, changer }` with `title` ("Voice Library", "Clone", "Analyze & Clone", "Design", "Narrate", "Dub", "Dictate", "Transcribe", "Voice Changer") and SF Symbol.
  - `@MainActor @Observable final class ModelStore { var models: [ModelInfo]; var downloads: [String: Double]; var lastError: String?; func refresh() async; func download(_ id: String) async }`
  - `struct ModelInfo: Decodable, Identifiable { let id, feature, license: String; let approx_bytes: Int64; let installed: Bool }`
- UI rules:
  - Sidebar lists all `Tool` cases plus a "Models" item at the bottom; non-M1 tools show `ComingSoonView`.
  - First launch with zero installed models opens Models. Models screen: one row per model (name, feature, size in GB, licence, Download / progress bar / "Installed"). Engine errors show as an inline banner with Retry; never a crash.
  - Models screen footer, verbatim: "Everything runs on your Mac. Audio, text and voices never leave it." Import sheet footer, verbatim: "Only clone voices you own or have permission to use. Generated audio is labelled as AI-generated."
  - Library: grid of cards (name, source badge, languages, ▶ preview via `AVAudioPlayer`). "Import Voice…" opens a sheet: file picker (audio types), name field, languages multi-select (ISO 639-1), required checkbox "I am this person, or I have their permission to clone their voice." Saved with `source: .imported`, consent `.attestation`. Context menu: Rename, Move to Trash.
- [ ] **Step 1: Write the failing tests** for `ModelStore` with a stub engine (inject a protocol `EngineCalling` that `EngineClient` conforms to):
  - `refreshPopulatesModels`
  - `downloadUpdatesProgressThenInstalled` — `downloads[id]` goes 0.5 → removed; `models` refreshed shows installed.
  - `engineErrorSetsLastErrorNotCrash` — stub throws `.terminated` → `lastError != nil`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement `ModelStore` + views. **Step 4:** Run → PASS.
- [ ] **Step 5: Manual check** — run the app in dev mode: download Whisper (or cancel midway, relaunch, confirm not "Installed"), import `speech_12s.m4a` as a voice, preview it, rename it, trash it; then turn Wi-Fi off and relaunch — app and Models screen still work.
- [ ] **Step 6:** Commit `app: shell, models and library screens`.

### Task 6: Bundle Python into the app

**Files:**
- Create: `scripts/bundle_python.sh`
- Modify: `project.yml` (pre-build script phase that runs it for Release only; output `Resources/python`)
- Test: `AppTests/EngineLocatorTests.swift`

**Interfaces:**
- Produces: `VoiceStudio.app/Contents/Resources/python/` = python-build-standalone 3.12 (aarch64-apple-darwin, `install_only_stripped`) with `voicestudio_engine` and locked deps installed via `uv pip install --python <that python> --no-cache ./engine` (from `uv.lock` export). Script is idempotent and caches the downloaded tarball in `build/cache/` with a SHA-256 check pinned in the script.
- [ ] **Step 1: Write the failing test** `bundledEngineIsPreferred` — given a temp bundle dir containing `Resources/python/bin/python3`, `EngineLocator.command(bundle:modelsDir:)` returns that executable with `["-m", "voicestudio_engine"]` and `VS_MODELS_DIR` set. (Add the `bundle: Bundle` parameter, defaulting to `.main`.)
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement script + locator change. **Step 4:** Run → PASS.
- [ ] **Step 5: Verify** — `xcodebuild -configuration Release build`, then launch the built app with `PATH=/usr/bin:/bin` and no `uv` → Models screen lists models (engine ran from bundle).
- [ ] **Step 6:** Commit `build: bundle standalone Python engine`.

### Task 7: Signed, notarized DMG + Sparkle updates

**Files:**
- Create: `scripts/release.sh`, `docs/RELEASING.md`
- Modify: `project.yml` / `Info.plist` (Sparkle keys), `App/VoiceStudioApp.swift` (updater + "Check for Updates…" menu item)

**Interfaces:**
- Consumes env: `DEVELOPER_ID` (e.g. "Developer ID Application: Name (TEAMID)"), `NOTARY_PROFILE` (a `notarytool store-credentials` profile name), `SPARKLE_FEED_URL`, `SPARKLE_ED_PUBLIC_KEY` (Info.plist `SUPublicEDKey`), version from `git describe --tags`.
- Produces: `dist/VoiceStudio-<version>.dmg` (signed, notarized, stapled) and updated `dist/appcast.xml` via Sparkle `generate_appcast`.

- [ ] **Step 1:** `release.sh` order: refuse if any manifest `license == "UNVERIFIED"` → `xcodebuild archive` → sign every Mach-O under `Resources/python` (find files where `file` reports Mach-O) with `codesign --force --options runtime --timestamp -s "$DEVELOPER_ID"` → sign Sparkle's nested helpers → sign the app with entitlements → `codesign --verify --deep --strict` → `hdiutil create` DMG → sign DMG → `xcrun notarytool submit --wait --keychain-profile "$NOTARY_PROFILE"` → `xcrun stapler staple` → `generate_appcast dist/`.
- [ ] **Step 2: Verify** — `spctl -a -vvv -t install dist/VoiceStudio-*.dmg` → "accepted, source=Notarized Developer ID"; on a second Mac user account, open the DMG, run the app, Models screen loads (Gatekeeper passes, bundled engine runs under hardened runtime).
- [ ] **Step 3: Verify update** — tag `v0.1.0` release, install it, tag `v0.1.1`, publish appcast; "Check for Updates…" offers and installs 0.1.1, and the imported voice is still in the library.
- [ ] **Step 4:** Write `docs/RELEASING.md` (one-time setup: Developer ID cert, notary profile, Sparkle key generation with `generate_keys`; per-release: tag + `scripts/release.sh` + upload DMG and appcast).
- [ ] **Step 5:** Commit `release: signing, notarization and Sparkle updates`.

---

## Later milestones (separate plans)

2 Transcribe + Dictate · 3 Narrate + Clone (record) · 4 Analyze & Clone (upload) · 5 Voice Changer · 6 Design · 7 Dub · 8 Live voice changer. Each gets its own plan written against the engine and library interfaces above.
