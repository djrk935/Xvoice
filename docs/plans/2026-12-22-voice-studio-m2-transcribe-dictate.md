# Voice Studio — Milestone 2: Transcribe + Dictate (localhost)

User decision 2026-12-22: "Start Milestone 2 — go on autopilot and finish it." Design calls below are the orchestrator's, marked where they narrow the spec.

**Goal:** In the localhost app, (1) **Transcribe**: drop an audio or video file → text with timestamps → copy or export TXT/SRT/VTT; (2) **Dictate**: press Record (or hold Space), speak, see interim text while speaking and the final text on release; history kept on this Mac.

**Spec:** `docs/specs/2026-12-22-voice-studio-design.md` · builds on `2026-12-22-voice-studio-m1-localhost.md` (its Global Constraints and Guard still apply).

## Scope calls (orchestrator)

- **Speaker labels are deferred to Milestone 4**, where diarization arrives for Analyze & Clone; Transcribe adds labels then. M2 transcripts have timestamps, no speakers.
- **System-wide Dictate** (global hotkey, typing into other apps) needs the Mac app; the localhost Dictate page works inside the page and says so in one line.
- No translation in Transcribe (Dub covers translation). No word-level timestamps.

## Global Constraints

- Engine: `mlx-whisper` (already added to `engine/pyproject.toml`), model `whisper-large-v3-turbo` loaded from `<VS_MODELS_DIR>/whisper-large-v3-turbo` (local path only — never a hub id, never network).
- One transcription runs at a time (one GPU). Everything else from the M1 localhost plan stands: 127.0.0.1 only, Host/Origin guard, no CDN, no framework, vanilla JS, ffmpeg via `VS_FFMPEG`/PATH, temp files always removed.
- Real-model tests are marked `@pytest.mark.model` and skip unless `VS_TEST_MODELS_DIR` points at a models dir with whisper installed. The default suite must stay fast and offline.

## API contract

### `voicestudio_engine/transcript.py` (pure functions)
- `to_txt(segments) -> str` — segment texts stripped, one per line.
- `to_srt(segments) -> str` — 1-based index, `HH:MM:SS,mmm --> HH:MM:SS,mmm`, text, blank line between cues.
- `to_vtt(segments) -> str` — starts `WEBVTT\n\n`, `HH:MM:SS.mmm --> HH:MM:SS.mmm`.
- segment = `{"start": float, "end": float, "text": str}`; empty segment texts are dropped.

### `voicestudio_engine/stt.py`
- `transcribe(audio, language: str = "auto", progress=None, cancelled=None) -> dict` where `audio` is a file path (decoded with ffmpeg, video OK) or a 16 kHz mono float32 numpy array.
  - Returns `{"language": "en", "duration_s": float, "segments": [...], "text": str, "txt": str, "srt": str, "vtt": str}`.
  - `language`: `"auto"` or a key of `mlx_whisper.tokenizer.LANGUAGES`; else `RpcError("bad_language")`.
  - Model not installed (`.complete` missing) → `RpcError("model_missing", "Download Whisper Large v3 Turbo in Models first.")`.
  - Undecodable file / no audio stream → `RpcError("unreadable_audio")`.
  - `progress(fraction, message)` called with "Loading model" first, then fractions from mlx-whisper's frame progress (hint: `mlx_whisper/transcribe.py` does `tqdm.tqdm(total=content_frames, ...)` with `verbose=False`; a shim on that module's `tqdm` is the hook). `cancelled()` is polled at the same hook; when true, stop by raising `RpcError("cancelled")`.
  - Holds a module-level lock: one transcription at a time. `busy() -> bool` reports whether it is held.
  - Decode options: `condition_on_previous_text=False` (fewer repetition loops); everything else default. Builder may tune `no_speech_threshold`/`hallucination_silence_threshold` if a test shows silence hallucinating text — ledger it.
- RPC `stt.languages` → `[{"code": "en", "name": "English"}, …]` sorted by name.

### `POST /api/transcribe` (multipart: `file`, `language`)
Reuses the M1 streaming upload (refactor the multipart code in `server.py` into one helper used by both `/api/voices` and this route; 500 MB cap → 413). Response `200 application/x-ndjson`: progress events `{"event":"progress","fraction","message"}` then one final `{"result": <transcribe dict>}` or `{"error":{code,message}}`. If another transcription holds the lock, first emit `{"event":"progress","fraction":0,"message":"Waiting for another transcription to finish"}` and wait. **Client disconnect cancels the transcription** (unlike downloads), releases the lock, removes the temp file.

### `POST /api/stt?language=auto` (Dictate)
Body: raw `audio/wav`, 16-bit PCM, mono, 16 kHz (the page encodes this), max 50 MB → 413. Parse with the stdlib `wave` module (no ffmpeg); wrong format → 400 `bad_audio`. If a file transcription is running → 409 `busy` immediately (never queue dictation behind a long file). Otherwise → `200 {"text": str, "language": str, "duration_s": float}`. Clips under 0.3 s → `{"text": ""}` without running the model.

## Web page

- Sidebar: Transcribe and Dictate lose their "Soon" badge.
- **Transcribe** (`#/transcribe`): file picker/drop (`audio/*,video/*`, ≤500 MB), language select (Auto + `stt.languages`), Transcribe button → one progress bar (upload %, then transcription %) with Cancel (aborts the request). Result: the file plays in an `<audio>`/`<video>` element from a local object URL; segment list with timestamps — clicking a timestamp seeks the player; full-text view; buttons Copy text, Download .txt / .srt / .vtt (file named after the source). `model_missing` → message with a link to Models. Starting a new file replaces the result after a confirm if the old one wasn't exported or copied.
- **Dictate** (`#/dictate`): language select, large Record toggle button, "Hold Space to talk" when focus is not in a text field. Capture with `getUserMedia` + `AudioWorklet` → 16 kHz mono Int16 WAV in the browser. While recording: every ~2 s send the current utterance (last ≤30 s) to `/api/stt` for interim text, shown dimmed; skip if a request is in flight. On stop: send the whole recording (auto-stop at 10 min with a notice) → final text appended to an editable "Current text" box with Copy. History in `localStorage` (newest first, max 200, per item Copy and Delete, Clear history with confirm). States: mic permission denied (how to allow it in the browser), no microphone, `busy` (Transcribe running), `model_missing`. One line: "Typing into other apps comes with the Mac app."
- Same design system (`docs/DESIGN.md`), accessibility bar as M1 (keyboard, labels, aria-live for progress and interim text, focus management, contrast in light and dark).

## Review Focus

1. Cancel / tab closed mid-transcription → work stops within one 30 s window, lock released, temp file gone, next transcription works.
2. Dictate while a file is transcribing → 409 busy and a clear message; two file transcriptions → the second waits with "Waiting…", both finish.
3. Whisper not installed → `model_missing` with a path to Models, on both pages.
4. Silence, music without speech, a 0.2 s click, a video without audio → no crash, no stuck UI; empty or `unreadable_audio` handled in plain words.
5. Mic denied / no mic / AudioContext at 44.1 or 48 kHz → correct 16 kHz WAV or a clear message; Record never stays "on" after an error.
