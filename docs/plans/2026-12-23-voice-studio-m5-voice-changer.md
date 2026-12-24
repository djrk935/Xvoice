# Voice Studio — Milestone 5: Voice Changer (localhost)

User decisions: "go on autopilot from now on" (2026-12-23), "resume autopilot" (2026-12-23); "Use Kim for now" (2026-12-23), so Kim is the background remover here too, with the same check before any public release. Every other design call is the orchestrator's, backed by the measurements below.

**Goal:** record yourself (or drop an audio or video file, up to 10 min), pick a voice (Studio Default or any library voice), press Convert, and the same words, timing and delivery come back in that voice. Play the original and the result one after the other (A/B), export WAV/MP3/M4A with the AI label and the Perth watermark, or try another voice on the same take without uploading again.

**Spec:** `docs/specs/2026-12-22-voice-studio-design.md` §2 (Voice Changer row), §5 Decisions ("Chatterbox VC is the one engine; it takes the library voice's `reference.wav` as target"). v1 is record-then-convert; live conversion stays a later milestone.

## Measurements (orchestrator's spike, 2026-12-23, Apple M1 Pro 16 GB; synthetic voices from macOS `say`; nothing was listened to)

Report, scripts and logs: `~/.voicestudio-spike/m5spike/` (`results/SPIKE-REPORT.md`, with each claim re-checked and corrected in its §8.1). Builders port from `scripts/vc_lib.py` (`convert_mlx`, `watermark`), `scripts/chunked.py` (cut plan, pad, crossfade), `scripts/cut_variant.py` (3 dB cut placement) and `scripts/cut_context.py` (640-sample grid). Read them; don't import them.

| Question | Result |
|---|---|
| Engine | Chatterbox's S3Gen, already inside the installed `chatterbox-mlx-v3` model (with `s3tokenizer-v2`). No download. Output 24 kHz, exactly as long as the input. |
| Backend | MLX, sharing Narrate's loaded model. RTF 0.37–0.39 warm. Torch on the GPU is ~0.01 cos better but its memory grows by 0.3–1.6 GB for every new input length (5 → 19 GB over 134 runs): ruled out. Torch on the CPU: RTF 1.25. |
| Memory | With `mx.set_cache_limit(0)`: 6.0–7.1 GB peak footprint per job, flat on 10 min of input (18 jobs, 97 min: 7.18 GB). Default cache: 10.5–12.8 GB, which pushes a 16 GB Mac into swap. The limit costs ~3% time. |
| Similarity | CAM++ to the target goes from 0.15–0.17 (source) to 0.63–0.68 (output); same voice against itself is 0.96–0.98. 91–92/98 outputs beat the source, 42/42 across genders. Content: Whisper error +0.04 on average (Arabic, Hindi +0.11–0.15). |
| Reference | First 10 s of `reference.wav` (Chatterbox's own limit), embedded once per job (0.3 s). 20 s gives +0.02–0.03 for 57–75% more time. Output loudness follows the reference, not the input (r = 0.84): a prompt at −27 LUFS gives output at −25.6 to −28.0 LUFS and stays off HiFT's 0.99 clamp; hot references (Studio Default, −14 LUFS) hit the clamp. |
| Long input | One pass fails: memory grows faster than length, and MLX stops at 15000 frames (~290 s). Similarity also falls with call length (0.49 single vs 0.62 chunked on the same windows). Chunks of 10–20 s all work; 15 s ties 20 s on speed and scores higher. 22–23 s of work per input minute. |
| Joins | 0.2 s pad of neighbouring audio on each side (keeps HiFT's 40 ms fade-in out); 20 ms linear crossfade: 0/17 clicks at hard cuts (0 ms: 3/17). Cuts on the 640-sample grid make every chunk's output exactly tokens × 960 samples. A tiny last chunk (0.76 s) ran at RTF 1.66 and made a 41 dB level step. |
| Noise | The converter rebuilds background noise: a −70 dBFS home floor comes back 25–48 dB below the speech. Kim on first: within 0–7 dB of clean; similarity +0.015 (10 dB SNR) to +0.087 (0 dB). Kim can't remove other voices or reverb. Kim costs RTF ~0.4 (time about doubles). |
| Hazard | **Input with no speech becomes loud noise:** pink noise at −40 dBFS comes out at −9 dBFS RMS, peak 0.99, even with Kim on. Digital silence stays silent. The spike's refusal rule was refuted (it refused real speech or passed a street bed). |
| Warnings tested | A clip-pile warning flags 41% of clean utterances: refuted. A two-voice warning (purity < 0.7) held 3/3 vs 0/21 but with a 0.006 margin. Quiet input (−50 dBFS) converts fine once the speech gate sees it levelled. |

## Decisions

- **Engine module `voicestudio_engine/changer.py`**, MLX only: `tts._backend("mlx").model` under `tts._lock`, for the whole job (Kim and conversion), so Narrate and Analyze & Clone stages wait for it and it waits for them. It never takes `models.analyzing` or `stt._lock`, so Dictate and Transcribe keep working beside it (Whisper stays loaded if it is). `mx.set_cache_limit(0)` for the job, the old limit restored after (as `analyze._analyze` does).
- **Shared job machinery, new `voicestudio_engine/jobs.py`:** Analyze's folder-and-JSON job pattern (state file written through `.tmp` + `os.replace`, a cancel event per live thread, "interrupted" when the engine stopped mid-job, delete-while-running moves the folder to the trash when its thread stops, 7-day trash at server start) moves out of `analyze.py` into a `Jobs` class both features use; Dub (M7) will be the third. **Analyze's behaviour and its RPC answers do not change**; its tests stay green (only their references to `analyze._jobs` / `analyze._write` may follow the move).
- **Jobs survive a page reload** (Analyze's pattern, not Narrate's stream): `VS_RENDERS_DIR/conversions/<uuid>/` holds `job.json`, `input.wav` (the decoded take, as `analyze._decode` writes it: 44.1 kHz mono), `stem.wav` (Kim's voices, kept so another voice on the same take skips Kim) and `out.wav`. Folders older than 7 days, and folders an upload left without `job.json`, go to the trash at server start. One conversion runs at a time (they queue on `tts._lock`).
- **Pipeline:**
  1. Decode (before any lock) with `analyze._decode` to 44.1 kHz; > 600 s → `too_long`; no audio stream → `unreadable_audio`. The upload is deleted once decoded.
  2. Remove background (default on, switchable): Kim through `analyze._kim` + `analyze._ola_stream` into `stem.wav`, unless a `stem.wav` from this take exists. Then drop Kim's function object and call `analyze._free_mlx()` before converting (dropping it is what frees it).
  3. Resample what is converted (stem or input) to 16 kHz. Level a copy to −23 LUFS and run `stt._speech` on it (its floor is absolute: quiet takes read as silent otherwise).
  4. **Refuse `no_speech`** when that gate finds < 1.0 s of speech, or, with removal on, when the stem's integrated loudness (`analyze._lufs`, gated) is below −60 LUFS (measured stems: quiet speech −50.5 dBFS, street −72.3, pink −92.6). With removal off, the message suggests turning it on (the gate's false refusals were all at 0 dB SNR, where removal helps anyway).
  5. Cut plan on the levelled 16 kHz audio, max chunk **15 s**: a pause is a non-speech run ≥ 0.2 s; take the latest pause whose middle lies in (start + 7.5 s, start + 15 s]; cut at the frame nearest its middle among frames within 3 dB of its quietest; no pause → the quietest 32 ms frame in that window; snap to the 640-sample grid. When what is left is ≤ 15 s it is the last chunk; when it is ≤ 30 s, aim the cut at its middle (window (start + R/4, start + 3R/4]) so the last two chunks are balanced.
  6. Reference: first 10 s of the voice's `reference.wav` (Studio Default: `tts.STUDIO_DEFAULT`), levelled to −27 LUFS in memory (the stored file is untouched), embedded once. Before each chunk: cancelled? → `cancelled`; reference gone? → `not_found` ("That voice is no longer in the library.").
  7. Convert each chunk with 0.2 s of neighbouring audio on each side (on the grid), keep the middle, join with 20 ms linear crossfades centred on the cuts.
  8. **Output guard (hearing safety):** a chunk whose converted loudness is above a threshold T (set from the build's measurement, see Tasks; speech lands near −27 LUFS pre-gain, noise-only input at about −9 dBFS RMS) is replaced by silence, and the job lists its time range in `muted` with a warning. All chunks muted → `no_speech`.
  9. Level the joined output to −16 LUFS, lowering the gain if needed so the peak stays ≤ −1 dBFS (gain only, no limiter). Mark once with Perth (`tts._Mlx`'s watermarker), write `out.wav` as 24 kHz 16-bit through `.tmp` + `os.replace`.
- **Waiting messages:** Narrate or an analysis stage waiting on a conversion say "Waiting for the Voice Changer to finish"; a conversion waiting says "Waiting for Narrate to finish", "Waiting for Analyze & Clone to finish" or "Waiting for another conversion to finish". This replaces the fixed labels at `tts.py` ("another narration") and `analyze._alone` ("Narrate") with whatever holds `tts._lock`.
- **Export:** factor the ffmpeg encode out of `narrate.export` (`LABEL`, `FORMATS`, the comment) and reuse it. File name: the take's name (or "Recording") + " – " + the voice name.
- **Targets:** Studio Default and every library voice. Studio Default is offered (unlike the spike's suggestion): it's synthetic, so there is no consent to record, and levelling the prompt fixes its clamp problem; it means a new user can try the changer before cloning anyone.
- **Spec deviations:** no language picker (the converter takes no language and converted all 10 languages tested without one); no "Beta" label in M5 (the spec ties it to designed voices, which M6 adds; M6 measures them through the changer and decides).
- **Not built in M5 (ledger them):** live conversion; the torch backend; inputs over 10 min; the two-voice and clipping warnings (one refuted, one on a 0.006 margin); dereverberation; a 20 s reference option; per-voice comparison history (another voice replaces `out.wav`).

## API contract

- `POST /api/changer` (multipart `file` ≤ 500 MB, any ffmpeg-readable audio/video; form fields `voice_id` (empty = Studio Default) and `remove_noise` (`"1"`/`"0"`)) → `201 {"id"}`; the job starts. 409 `model_missing` (names the models) before the upload is accepted if Chatterbox (MLX + tokenizer) or, with removal on, Kim is missing. 404 `not_found` for an unknown voice.
- RPC `changer.get {"id"}` → `{"id","created_at","file_name","status":"queued"|"running"|"done"|"error"|"cancelled","stage":"decode"|"clean"|"convert","progress":0..1,"waiting":str|null,"error"?:{"code","message"},"duration_s","voice_id","voice_name","remove_noise","muted":[[start,end],...],"warnings":[str]}`.
- RPC `changer.convert {"id","voice_id","remove_noise"}` → re-runs on the stored take (reuses `stem.wav` when removal is on); `busy` if the job is still running.
- RPC `changer.cancel`, `changer.delete` (to trash), `changer.list` (recent jobs: id, created_at, status, file_name, voice_name).
- `GET /api/changer/{id}/input.wav`, `GET /api/changer/{id}/out.wav` (404 until done), `GET /api/changer/{id}/export?format=wav|mp3|m4a` (attachment, AI-label comment). UUID validation on every route; the existing Origin guard applies.

## Web page

- Sidebar: Voice Changer loses "Soon". `#/changer` (and `#/changer/<id>`, which resumes a job after a reload).
- Step 1, the take: Record (raw microphone, echo cancellation and noise suppression off as Clone's sample does, at 44.1 kHz; timer, level meter, stops at 10:00) or drop/choose a file (500 MB pre-check). A player for the take.
- Step 2: voice list (Studio Default first, then library voices, as Narrate's picker); "Remove background noise first" (on; "Cleaner result; takes about twice as long"); Convert.
- Running: stage, progress bar, waiting message, "about N min" (0.4 × duration, × 2 with removal, + 5 s to load), Cancel. `role=status` updates; focus moves to the result when done.
- Done: "Original" and "<voice name>" players (A/B), export WAV/MP3/M4A, "Try another voice" (pick, Convert again; the take is not uploaded again). A notice lists muted ranges, if any. `no_speech` → "No speech found in this recording." (+ "Try turning on Remove background noise." when it was off).
- Recent conversions under the input area (open, delete). Notes: "Everything stays on this Mac." and "Only change your voice into voices you have the right to use. Every file is marked as AI-generated."
- `model_missing` → names the models and links to Models (Kim missing with removal on: also offers to turn removal off).

## Tasks

1. **`jobs.py` + Analyze on it**, no behaviour change; the default and real-model Analyze tests pass.
2. **`changer.py`, routes, labels, export helper**, with tests that need no model: the cut plan (pause choice, 3 dB placement, grid, balanced last two, fallback), the crossfade join (length exact, no step at a join), levelling (−16 LUFS, peak cap), the refusal rule, the guard, the job lifecycle (reload → interrupted, delete while running, trash), routes (UUID checks, `busy`, `model_missing`, export names). Real-model tests (marker `model`): a `say` take of ~40 s (3 chunks) to Studio Default and to a cloned voice: output duration = input duration within one token (40 ms), Perth detected, CAM++ to target above the source's, no 0.99 clamp; pink noise and a street bed refused or fully muted with removal on and off; a −50 dBFS take converts.
3. **Guard measurement (real models, before T is fixed):** with removal off and on, convert the spike's no-speech inputs (pink −40 dBFS, street −25, music −25, babble −25) and ≥ 12 speech takes (clean, quiet, 0 dB SNR, reverb) with the −27 LUFS prompt; record each chunk's pre-gain loudness and peak; set T in the middle of the gap and record the numbers in the decisions doc. If the ranges overlap, the guard also requires the chunk to have < 1 s of gated speech; record that ruling.
4. **Page**, against the contract above; works with keyboard only; no console errors; checked in the browser against the running engine.

## Review Focus

1. Noise-only or music-only input, with removal on and off, never produces a loud file: refused, or every loud chunk muted.
2. A 10-minute take: memory stays near 7 GB, progress moves, Cancel stops within one chunk (~5 s), a page reload mid-job picks the job up, output length equals input length, no audible click or level step at joins.
3. Locking: a conversion and a narration, a conversion and an analysis, two conversions: each waits with the right message, none deadlocks, Dictate keeps working during a conversion, the cache limit is restored after a failed or cancelled job.
4. Deleting the target voice mid-job → `not_found`, not a crash or a half file; deleting the job mid-run trashes it once stopped.
5. Path and range checks on every route; uploads over 500 MB refused; the export carries the AI label; offline run with the network blocked, as M3's offline test does.
