# Voice Studio — Milestone 1, localhost stage

Replaces Tasks 3–7 of `2026-12-22-voice-studio-m1-foundation.md` (user decision, 2026-12-22: "start on a localhost"). Tasks 1–2 (engine RPC loop, model downloads) are done and reused unchanged. The SwiftUI app comes after the features exist; it will reuse the same engine and the same voice folders.

**Goal:** run `uv run voicestudio` → browser opens `http://127.0.0.1:8765` → Models screen (download with progress) and Voice Library (import a voice from an audio **or video** file, preview, rename, delete), all on-device.

## Global Constraints (in addition to the foundation plan's)

- Server binds **127.0.0.1 only**. Port from `VS_PORT`, default `8765`.
- Python only, inside `engine/`. New deps: `fastapi`, `uvicorn`, `python-multipart`; dev: `httpx` (for TestClient). No frontend build step, no JS framework, no CDN — vanilla HTML/CSS/JS served from `engine/voicestudio_engine/web/`.
- ffmpeg from `VS_FFMPEG` or `ffmpeg` on PATH (installed via Homebrew on the dev Mac; bundled later).
- Dirs: `VS_MODELS_DIR` default `~/Library/Application Support/VoiceStudio/models`; `VS_VOICES_DIR` default `~/Library/Application Support/VoiceStudio/voices`.
- The stdio entry point (`python -m voicestudio_engine`) keeps working unchanged — the future Mac app uses it.
- Nothing is ever hard-deleted: voice delete moves the folder to `~/.Trash/`.
- No agent commits; the orchestrator commits after review.

## API contract

### Guard (every request)
- 403 unless `Host` is exactly `127.0.0.1:<port>` or `localhost:<port>` (blocks DNS rebinding).
- 403 for any non-GET request unless `Origin` is present and equals `http://127.0.0.1:<port>` or `http://localhost:<port>` (blocks other websites from driving the server).

### `POST /api/rpc`
Body `{"method": str, "params": object}`. Response `200 application/x-ndjson`: zero or more `{"event":"progress","fraction":float,"message":str}` lines, then exactly one final line `{"result": any}` or `{"error":{"code":str,"message":str}}`. Dispatches to `rpc.HANDLERS` via `rpc.handle(req, send=...)` run in a worker thread; if the client disconnects the handler still runs to completion (a download is not abandoned half-way). `debug.*` methods exist only when `VS_ENGINE_DEBUG=1`. Malformed body → final line with `bad_params`.

### Library (`voicestudio_engine/library.py`)
Python API used by the server:
- `voices_dir() -> Path`
- `import_voice(src: Path, name: str, languages: list[str], consent: bool) -> dict` — raises `RpcError` with codes `empty_name`, `name_too_long` (>100 chars after trim), `consent_required`, `bad_language` (not a 2-letter lowercase ISO 639-1 code), `unreadable_audio` (ffmpeg fails / no audio stream), `too_short` (< 10 s of audio). Converts with ffmpeg to 24 kHz mono s16le WAV, keeping the first 30 s. Writes `<voices>/.tmp-<uuid>/` then renames to `<voices>/<uuid>/`, so a failure leaves nothing behind.
- `reference_path(voice_id: str) -> Path` — raises `RpcError("not_found")` unless `voice_id` is a canonical UUID and the voice folder is valid (prevents path traversal).

RPC methods registered by `library.py`:
- `library.list` → list of voices, newest first. Folders with missing/corrupt `voice.json` or missing `reference.wav`, `.tmp-*` folders and stray files are skipped, never raise.
- `library.rename {"id","name"}` → updated voice (same name validation).
- `library.delete {"id"}` → `{}`; moves folder to `~/.Trash/<name>-<uuid>` (unique).

Voice JSON (`voice.json` and API):
```json
{"id": "<uuid>", "name": "Mom 🎙️", "source": "imported", "languages": ["en","sw"],
 "created_at": "2026-12-22T10:00:00Z", "duration_s": 12.3,
 "consent": {"kind": "attestation", "text": "I am this person, or I have their permission to clone their voice.", "date": "2026-12-22T10:00:00Z"}}
```

### `POST /api/voices` (multipart)
Fields `file`, `name`, `languages` (comma-separated), `consent` (`"true"` to agree). Streams the upload to a temp file (cap **500 MB** → 413 `file_too_large`), calls `import_voice`, deletes the temp file. `201` + voice JSON, or `400 {"error":{code,message}}`.

### `GET /api/voices/{id}/audio`
`reference.wav` as `audio/wav`; 404 `{"error":{"code":"not_found"}}`.

### Static
`GET /` → `web/index.html`; `GET /static/*` → `web/`.

### Models: concurrency
`models.download` holds a per-model lock, so two simultaneous downloads of the same model (two tabs, double click) don't write the same folder at once; the second waits and then returns the installed path.

### Launcher
`[project.scripts] voicestudio = "voicestudio_engine.server:main"` — sets dir defaults and `HF_HUB_OFFLINE=1`, creates dirs, imports `models` and `library` (registering their methods), runs uvicorn on `127.0.0.1:VS_PORT`, opens the browser unless `VS_NO_BROWSER=1`.

## Web page (`web/index.html`, `app.js`, `style.css`)

- Left sidebar: Voice Library, Clone, Analyze & Clone, Design, Narrate, Dub, Dictate, Transcribe, Voice Changer, and Models at the bottom. Hash routing (`#/library`, `#/models`, …). Tools not in this milestone show a "Coming soon" panel naming the milestone.
- First load with zero installed models → Models.
- **Models:** one row per model: name, feature, size in GB (1 decimal), licence, and Download button → progress bar with % → "Installed". Engine errors show as an inline banner with Retry. Footer verbatim: "Everything runs on your Mac. Audio, text and voices never leave it."
- **Voice Library:** grid of cards (name, source badge, languages, duration, `<audio controls>` preview from `/api/voices/{id}/audio`, Rename, Move to Trash with confirmation). Empty state explains how to add a voice. "Import voice" opens a `<dialog>`: file input `accept="audio/*,video/*"`, name, language checkboxes (en, es, fr, de, pt, it, zh, ja, sw, ar, hi), required checkbox "I am this person, or I have their permission to clone their voice.", Save disabled until valid; server errors shown inline in the dialog in plain words (e.g. too_short → "That clip has less than 10 seconds of speech. Use a longer recording."). Footer verbatim: "Only clone voices you own or have permission to use. Generated audio is labelled as AI-generated."
- Light + dark via `prefers-color-scheme`; keyboard reachable; visible focus; labels on every control; `aria-live` region for progress and errors.

## Review Focus

1. Another website open in the same browser tries to POST to the server (CSRF / DNS rebinding) → 403.
2. `voice_id` like `../../etc` or a non-UUID → 404, no file read outside the library.
3. Video file with no audio track, a 0-byte file, a text file renamed `.mp3` → `unreadable_audio`, nothing left in the library.
4. Browser tab closed mid-download, then reopened → download finishes or resumes; never shown as installed while partial; double-click Download doesn't corrupt.
5. Upload over 500 MB → 413 without filling the disk; temp file always removed.
