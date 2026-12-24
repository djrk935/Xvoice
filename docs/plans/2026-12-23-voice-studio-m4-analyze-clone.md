# Voice Studio — Milestone 4: Analyze & Clone (upload) (localhost)

User decisions: "go on autopilot from now on" (2026-12-23); "Use Kim for now" (2026-12-23) — Kim is the default separator, to be checked again before any public release (its weights are MIT, its training data non-commercial). Design calls are the orchestrator's, backed by the measurements below.

**Goal:** drop a video or audio file → the app separates voice from background, finds the speakers, shows one card per speaker (talk time, language, 3 snippets, quality score), preselects the main talker, auto-picks the cleanest 10–20 s of the chosen speaker, lets the user audition and adjust those segments, asks for the permission tick, and saves the voice to the library (`source: "uploaded"`). The file's transcript, with speaker labels, is shown alongside and exports as TXT/SRT/VTT.

**Spec:** `docs/specs/2026-12-22-voice-studio-design.md` §2 (Analyze & Clone row), §4 (upload clone: permission tick). Correction to the spec: it lists "Demucs MIT" — Demucs's weights carry no licence grant and it is not used.

## Measurements (orchestrator's spike, 2026-12-23, Apple M1 Pro 16 GB, synthetic corpus: macOS `say` voices, numpy backgrounds)

Raw results, scripts and logs: `~/.voicestudio-spike/m4spike/` (`results/separation.md`, `speakers.md`, `scoring.md`, `e2e.md`, `timing.md`). Builders port code from `scripts/models.py` (`kim_vocals`, `load_nemotron`, `campplus_embed`), `scripts/sep_lib.py` (`ola`), `scripts/spk_common.py` (segmenter), `scripts/score_signals.py` / `score_analyze.py` (signals, ramps), `scripts/e2e_prep.py` (units, gates, assembly) and `scripts/timing.py` (streamed Kim) — read them, don't import them.

| Question | Result |
|---|---|
| Separator | Kim Mel-RoFormer (MLX): SI-SDR 13.4 dB vs DBS-TIGER 10.0; WER after separation 24% vs 29%; e2e 20.7 vs 13.7 dB. No seam penalty. Neither separates voice from voice (babble): picking the person is diarization's and scoring's job. |
| DeepFilterNet3 after Kim | neutral to harmful (e2e 20.7 → 11.4 dB; WER up). Not used. |
| Diarization | Nemotron-3-Diarization: DER 1.0–1.3% on the test half without babble, 0.1–0.4% on 30 min, right speaker count; ~300× real time. sherpa (pyannote-seg + CAM++) worse on speaker count. Babble backgrounds produce extra speakers. |
| Speaker check | CAM++ (sherpa-onnx): same voice 0.91–0.93, different 0.17–0.24; gate at cosine 0.742 to the chosen centroid. |
| End to end | 3/3 vlogs: right person preselected; reference 100% the target, 10.3–11.2 s. Clones from the pipeline beat clones from the raw upload in 17/18 takes (CAM++ +0.048); the gap to perfect separation is 0.019 (noise). |
| Time | 30 min upload → 16 min (Kim 76%, per-unit Whisper 21%). Kim 2.5× real time. |
| Memory | `mx.set_cache_limit(0)` cuts peaks by 1.3–2 GB at 0–12% time. Kim streamed file-to-file: flat 3.7 GB on 60 min (in-memory: grows 89 MB/min). One model at a time fits 8 GB. |
| Found bugs | (1) The engine's STT speech gate returns an empty transcript for noisy raw uploads; it works on the Kim stem → transcribe the stem. (2) The per-unit clip gate (pile > 0.004) rejected 20% of clean target units on 1–12 s units → no per-unit clip gate. |

## Decisions

- **Models (manifest, feature `analyze`):**
  - `kim-vocal-2-mlx`: `mlx-community/mel-roformer-kim-vocal-2-mlx` rev `64cbfcb004e39430e5f584552c05949440ec39ce`, `config.json` + `model.safetensors` (+ `LICENSE`), ~456.5 MB, licence recorded as unclear: MIT per the MLX conversion's `LICENSE`, but GPL-3.0 per the weights author's June 2025 tag (mlx-audio 0.6.13's `MelRoFormerConfig.kim_vocal_2` docstring); training data non-commercial; re-check before release.
  - `nemotron-3-diarization`: `mlx-community/Nemotron-3-Diarization` rev `59ed2dbfc1346dcea9d423c71306a3a2499c568f`, `config.json` + `model.safetensors`, ~198.6 MB, licence `"openmdw-1.1"`. Run in bf16 (q8 saves 150 MB but is 16% slower; one model at a time anyway).
  - `campplus-voxceleb`: not on the Hub. `https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx`, sha256 `98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5`, 29,596,979 B, apache-2.0. Smallest change to `models.py`: `ModelSpec.repo` may be `None` (skip `snapshot_download`), and an `extras` entry whose URL doesn't end in `.zip` is saved as `<id>/<folder>/<basename>` after the same checksum check.
  - Analyze also needs `whisper-large-v3-turbo` (already in the manifest).
- **New dependency:** `sherpa-onnx==2.0.4` (Apache-2.0; for CAM++ embeddings only). Nothing else; Kim and Nemotron load through the installed mlx-audio 0.6.13.
- **Pipeline** (`voicestudio_engine/analyze.py`), one stage and one model in memory at a time across features (each stage that loads a model holds `models.analyzing`, TTS's lock and Whisper's, so no synthesis or transcription runs beside it and none starts until it ends; TTS and Whisper are unloaded first), `mx.set_cache_limit(0)` for the job:
  1. Decode with ffmpeg to 44.1 kHz mono float32 (`-map 0:a:0`); reject > 60 min (`too_long`) and no audio (`unreadable_audio`).
  2. Kim vocals: 8 s windows, 50% Hann overlap-add, one window per forward pass, **streamed to `stem.wav` on disk** (port the spike's streamed variant; it must match the in-memory output within 1e-6). Background = mixture − stem, never stored.
  3. Resample stem to 16 kHz. Nemotron on the 16 kHz **mixture** (as measured): threshold 0.5, min_duration 0.2, merge_gap 0.5, drop speakers with < 1 s total. Rank speakers by talk time; the top one is preselected.
  4. Transcript: `stt.transcribe(stem16k)` once (fixes found bug 1); each segment gets the speaker with the most overlap; a speaker's language = majority language of their segments (one language per file if `stt` only reports one — then that).
  5. Units per speaker: their turns minus 0.3 s around any other speaker's turn, split at pauses ≥ 0.25 s (`stt._speech` on the stem at −23 LUFS), 1–12 s, padding 0.05 s before / 0.10 s after.
  6. Unit score: weighted geometric mean, sub-scores floored at 0.05 — bg 0.25, purity (min CAM++ cosine over 3 s windows vs the speaker centroid) 0.25, reverb (offset_drop) 0.20, floor 0.10, pause 0.05, rate 0.05 (the spike's weights with clip removed; the geometric mean divides by their sum, 0.90). Ramps from `score_analyze.py`.
  7. Gates (unit excluded from auto-pick, still listed): < 2 s; min3 purity < 0.5; CAM++ cosine to the chosen centroid < 0.742; best-matching centroid is another speaker. **No per-unit clip gate** (bug 2); instead a file-level clip pile over the whole mixture > 0.004 shows "This recording may be clipped" on the cards.
  8. Assembly (at pick time): head = best continuous unit run of 6–12 s; fill to 10 s with the best remaining units; extend past 10 s only with units at bg_snr ≥ 25 dB and score ≥ 0.9 × head's, up to 20 s. 20 ms raised-cosine crossfades, gain to −27 LUFS. Then Whisper on the chosen units only (≤ ~10 calls): drop a unit with avg_logprob < −1, compression ratio > 2.4, no letters, or a language other than the speaker's, and refill. Saved through `library.import_voice(..., consent=True, source="uploaded")`.
  - Card quality score = mean score of the speaker's 3 best passing units, shown 0–100. Snippets = 3 best passing units (≤ 6 s each), cut from the stem.
  - A speaker whose passing units total < 10 s gets "Not enough clean speech to clone" and can't be saved.
- **Jobs survive a page reload:** the job runs in a background thread; state lives in `VS_RENDERS_DIR/analyses/<uuid>/analysis.json` (`status: queued|running|done|error|cancelled`, `stage`, `progress`, results); the page polls. One analysis at a time (a second waits in `queued`). Folders older than 7 days go to the trash dir at server start, as narrations do; so do folders with no `analysis.json` (an upload cut short), and a job the engine stopped loses its `upload` and `mix.wav`. The original upload is deleted once decoded.
- **Not built in M4 (ledger them):** DBS-TIGER fallback (doesn't fit 8 GB, 0.34–0.8× real time; its 4 MPS fixes stay recorded in the spike's `vendor/vs_dbs/CHANGES.md` until the release licence check decides); DeepFilterNet3 / dereverberation; DNSMOS; model Unload buttons and the CPU-render warning (the inspiration notes' M4 candidates: everything here is MLX on the GPU and freed after each stage, so neither has a case yet).

## API contract

- `POST /api/analyze` (multipart `file`, ≤ 4 GB, any ffmpeg-readable audio/video) → `201 {"id"}`; job starts. 400 `unreadable_audio` / `too_long` once decoded (reported through the job's `error`). 409 `model_missing` (names the models) before the upload is accepted if any `analyze` model or Whisper is missing.
- RPC `analyze.get {"id"}` → `{"id","status","stage":"decode"|"separate"|"speakers"|"transcribe"|"score","progress":0..1,"waiting"?:"Waiting for Narrate to finish"|null,"error"?,"duration_s","clipped":bool,"speakers":[{"id","talk_s","language","quality":0..100,"enough":bool,"snippets":[{"start","end"}],"units":[{"start","end","score","passed":bool,"reason"?}]}],"transcript":[{"start","end","text","speaker"}]}`.
- RPC `analyze.cancel {"id"}`, `analyze.delete {"id"}` (to trash), `analyze.list {}` (recent jobs: id, created_at, status, file name).
- RPC `analyze.pick {"id","speaker","units"?:[[start,end],...]}` → assembles (default auto-pick, or the user's units) → `{"units":[[start,end],...],"duration_s","warnings":[...]}` and writes `pick.wav`. Errors: `not_enough_speech`, `too_short` (< 10 s chosen), `too_long` (> 30 s chosen).
- `POST /api/analyze/{id}/save` (JSON `{"name","languages","consent":true,"speaker","units"}`, the last two the pick the page shows) → `library.import_voice(pick.wav, ..., consent=True, source="uploaded")` → 201 voice. 400 `consent_required` without the tick; 409 `pick_changed` if another window has picked since (an `analyze.pick` whose page is gone never replaces `pick.wav`).
- `GET /api/analyze/{id}/audio?start=&end=` → WAV cut from the stem (≤ 30 s; UUID and range validation; 404 otherwise). `GET /api/analyze/{id}/pick.wav`.
- `GET /api/analyze/{id}/transcript?format=txt|srt|vtt` → `transcript.py` exporters with `Speaker N: ` prefixes; attachment named after the upload.

## Web page

- Sidebar: Analyze loses "Soon". `#/analyze`: drop zone (file picker too) → stage list with a progress bar and Cancel ("about N min for this file" from 0.55 × duration); reloading the page resumes the current job (id in the URL: `#/analyze/<id>`); recent analyses listed under the drop zone.
- Done: speaker cards ranked by talk time (the top one preselected), each with talk time, language, quality, 3 snippet ▶ buttons, and warnings. Transcript panel beside the cards (speaker-coloured, export menu TXT/SRT/VTT).
- Picking a speaker → "Chosen segments": the auto-picked units as rows (▶, time range, score, remove), an "Add" list of the other passing units, total length with the 10–30 s rule, ▶ of the assembled reference. Then name, languages (preset to the detected one), the permission tick ("I am this person, or I have their permission to clone their voice"), Save → the voice appears in the Library with an "Uploaded" badge.
- `model_missing` → names the models and links to Models.

## Review Focus

1. A 30-min video upload: progress moves through every stage, memory stays flat (streamed Kim, one model at a time), Cancel stops within one window, a page reload mid-job picks the job back up.
2. Noisy upload (pink noise at −5 dB): transcript is not empty (stem, not upload) and the cards still appear.
3. Two similar voices (same gender, same language): another speaker's units never reach the auto-pick (CAM++ gates); the user can still pick either.
4. Save cannot skip the permission tick or a 10–30 s reference; path/range checks on the audio route; foreign Origin blocked (existing guard).
5. Offline: the whole job runs with the network blocked (proxy trick + fresh HOME), as M3's offline test does.
