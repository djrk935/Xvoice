# Voice Studio — Milestone 5 decisions (Voice Changer)

Plan: `2026-12-23-voice-studio-m5-voice-changer.md`. Built under the user's "do less checks and implement the project first, check will be later" (2026-12-23): fast tests only. **The real-model checks below are deferred, not done.**

Verified at commit time: default suite 695 passed, 44 skipped (`uv run pytest -q`); `node --check app.js` OK; the page's calls compared field by field with the engine's routes and RPCs (names, types, Studio Default as `voice_id` "" ↔ null, `remove_noise` "1"/"0" in the form and a boolean in the RPC, status and stage values, URLs, error codes).

## What was built

- `jobs.py`: Analyze's folder-and-JSON job machinery as a shared `Jobs` class (restart in place, `busy` while a thread is alive); Analyze moved onto it unchanged; `tests/test_jobs.py`.
- `changer.py`: the plan's pipeline steps 1–9, the RPCs `changer.get/convert/cancel/delete/list`, 7-day trash at start-up; `tests/test_changer.py` (83 fast tests, 8 real-model tests written, not run).
- `tts.py` / `analyze.py`: whatever holds `tts._lock` names itself, so every waiting message names the right feature; one shared, reference-counted MLX cache-limit helper (`analyze._no_cache()`) for Analyze and the changer; `analyze._decode` takes a length cap.
- `narrate.encode(src, fmt)`: the ffmpeg export step, now shared by Narrate and the changer.
- `server.py`: `POST /api/changer`, `GET /api/changer/{id}/input.wav|out.wav|export`.
- Page: `#/changer` and `#/changer/<id>` (record at 44.1 kHz with the raw microphone or drop a file, voice picker shared with Narrate, noise removal on by default, job panel with stages, waiting messages and Cancel, A/B players, WAV/MP3/M4A links, Try another voice, muted-range notice, recent conversions, model-missing notice with "Turn off noise removal").

## Rulings (what was decided where the plan was silent or wrong — cost if wrong)

Engine:
1. `POST /api/changer` checks Chatterbox before reading the body; Kim and the voice can only be checked after the multipart form is parsed (their fields are inside it), and the upload is then deleted — with Kim missing, up to 500 MB is read before the 409 (the page disables Convert in that case, so only a race reaches it).
2. When ≤ 30 s is left, the cut window is clamped to (start + max(R/4, R − 15 s), start + min(3R/4, 15 s)] and the pause nearest the middle is taken — the plan's window allowed a 22.5 s chunk — near R = 30 s the window is tiny and the cut may miss a pause (crossfaded hard cuts cost almost nothing in the spike).
3. A window with no whole 32 ms frame cuts at its middle, snapped to the grid — none measured.
4. `input.wav`, `stem.wav`, `out.wav` are written whole and renamed; all three temporary files are in the job's lost files — so a killed Kim never leaves a partial stem that the next voice reuses — none.
5. The MLX cache limit is reference-counted across overlapping jobs — two threads saving and restoring it could leave it stuck at 0 — none.
6. `tts._holder` stores a kind; `tts.holder(me)` turns it into "Narrate" / "Analyze & Clone" / "the Voice Changer", or "another narration/analysis/conversion" for the same kind — a stale label only if code takes the lock without naming itself.
7. `analyze._decode(..., max_s)` resolved at call time, so the changer says "longer than 10 minutes" — none.
8. 44.1 → 16 kHz with mlx-audio's `resample_audio` (the tokenizer's own filter, as the spike measured) — ~3.9 s on a 10-minute take.
9. The guard measures each chunk's kept span (cut to cut) before levelling; a muted chunk becomes zeros and the neighbouring crossfades fade into it; all muted → `no_speech` — to be revisited with the guard measurement.
10. The speech gate and refusal run inside `tts._lock`, after Kim, even with removal off — a no-speech take with removal off waits for a running narration before it is refused.
11. `changer.convert` answers `busy` from the stored status before its other checks — none.
12. `changer.convert` on a job with no `input.wav` → `not_found` ("This conversion has no recording to convert. Add the file again.") — none.
13. `remove_noise`: form "1"/"0" (absent = "1", other = 400 `bad_params`); RPC boolean (absent = true) — none.
14. A re-run deletes the old `out.wav` as it starts (404 / export 409 until done; a cancelled re-run loses the earlier result); export copies `out.wav` before ffmpeg reads it — after a cancelled "try another voice" the earlier result is gone.
15. Export name: file stem (≤ 60 chars, or "Recording") + " – " + voice name (≤ 40); ASCII fallback " - " — long names are shortened.
16. Reference read at 24 kHz with mlx-audio's loader; first 10 s levelled to −27 LUFS in memory and clipped to ±1 — none.
17. Progress shares: decode 0.02 (when decoding), clean 0.49 (when Kim runs), convert the rest — the bar may move unevenly.
18. Real-model tests ask for CAM++ to the target ≥ the source's + 0.1, and check the 0.99 clamp on raw chunk output — stricter than the plan.

Page:
19. Three views (take / job / result); the voice + Convert form sits under the result as "Try another voice" / "Convert again" — rework of one panel if wrong.
20. A failed or cancelled job whose take was read opens as the result view with "Convert again" (the `no_speech` fix — turn removal on — needs a re-run, not a new upload).
21. The stage or waiting message has its own line above the progress bar (no sideways shift) — a small departure from DESIGN's run row.
22. Export is three download links (Analyze's pattern) — an export failure shows as a failed browser download.
23. Only `muted` is shown, not `warnings` (the one warning restates it) — a future warning of another kind would not show.
24. The estimate doubles whenever removal is on, even when the stem is reused — "Try another voice" shows about twice the real time.
25. Files are checked only for size before upload — a long file uploads before the 10-minute refusal.
26. One player at a time across take, original, result and previews (DESIGN rule).
27. `docs/DESIGN.md` not yet updated with the Voice Changer component (owed).
28. `not_found` text depends on the call: voice gone (upload, job errors) vs conversion gone (cancel, delete).
29. "Try another voice" stays disabled when Kim is missing with removal on, even if a stem exists (`changer.get` doesn't report one) — rare.

## Deferred checks (run in the check batch)

1. Real-model tests: `cd engine && VS_TEST_MODELS_DIR="$HOME/Library/Application Support/VoiceStudio/models" uv run pytest -q -m model tests/test_changer.py` (8), and `tests/test_analyze.py tests/test_tts.py` (their locking and cache code changed; Analyze moved onto `jobs.py`).
2. **Guard measurement (plan Task 3): `GUARD_LUFS = -18` is provisional.** Done 2026-12-24, see the results below. Measure pre-gain chunk loudness and peak on the spike's no-speech inputs (pink −40 dBFS; street, music, babble −25 dBFS) and ≥ 12 speech takes (clean, quiet, 0 dB SNR, reverb), removal on and off; set the threshold in the gap; record the numbers here.
3. A 10-minute take with removal on: ~7 GB peak, progress, Cancel within one chunk, reload mid-job, output length = input length, joins (listen).
4. Live locking: conversion + narration, + analysis, + another conversion; Dictate during a conversion; cache limit restored after failed and cancelled jobs.
5. Perth on MP3 and M4A exports; an offline run with the network blocked.
6. Browser walkthrough of the page (the page step's list: record, file, picker, convert, A/B, exports, try another voice, no_speech, missing models, recent list, keyboard only, 390 px, dark mode, reduced motion), including whether Safari, Chrome and Firefox play the 32-bit float `input.wav` (if not, serve it as 16-bit).
7. Listening: real voices and a real microphone, nothing was listened to in the spike either.

## Check batch results (2026-12-24)

- **"Won't record or convert" (reported by the user).** Engine up on 127.0.0.1:8765; Convert, the converter model (Chatterbox S3Gen, MLX) and Kim all work: a 6.7 s file came back done in about 10 s, the same length, −18.3 LUFS, peak 0.93, nothing muted. The cause was the window: an app's built-in browser that blocks the microphone outright (`NotAllowedError`, permission state `denied`, nothing to allow). With no take, Convert stays disabled. In a window that allows the microphone, a 12.2 s recording converted into a cloned voice with no error.
- **Fix:** the blocked-microphone message told the user to click an icon in an address bar such a window doesn't have. It now adds "If this window has no address bar, open <host> in Safari or Chrome", and on the Voice Changer "You can also choose an audio or video file instead" (`micProblem(e, instead)` in `app.js`). The Mac app was checked too: `com.apple.security.device.audio-input` is in the built app's entitlements, `NSMicrophoneUsageDescription` is set, and `WebCoordinator` grants the microphone to the page's own host and port; macOS's prompt itself needs the user.
- **Real-model tests:** all `test_changer.py` real tests pass except `test_real_a_take_with_no_speech_is_refused_or_muted_whole[street-removal-off]` (status done, not `no_speech`): with removal off only `speech_s < 1.0` refuses, and the gate hears passing cars as speech. Deferred check 2 (the guard measurement) is still open and now has a failing test behind it.
- **Guard measurement (check 2).** 234 rows of takes × removal off/on × Studio Default/a clone, chunk by chunk: converted speech lands at −26 to −29 LUFS before gain, noise anywhere from −9 to −55 LUFS, so loudness alone can't tell a quiet garble from speech; `GUARD_LUFS = -18` stays, for hearing safety only. What does tell them apart is the converted chunk's CAM++ cosine to the voice's first 10 s: speech 0.27–0.87 (lowest: Spanish in 0 dB crowd noise), noise with no voices in it ≤ 0.17, sung music 0.10–0.23 (a few chunks to 0.43), crowd babble 0.13–0.47. Data and scripts: `~/.voicestudio-spike/m5spike/guard-2026-12-24/`.
- **Fix: the voice check (`SIM_FLOOR = 0.2`, `_unlike`, `_frames`).** A converted chunk is muted when it is too loud or sounds unlike the voice; CAM++ (29.6 MB) is now one of the Voice Changer's models, removal on or off. Rulings, after two reviews and a second measurement with the real converter:
  - A chunk is judged whole first, as the first version did. Judged only on what the gate heard as speech, a noisy or reverberant take the gate hears in scraps of 3–5 frames sounds like no one (two real-speech takes of 287 replayed: one muted, one refused, their whole chunks at 0.35 and 0.46).
  - When the whole chunk sounds unlike the voice, what the gate heard as speech in it is judged on its own, and if that passes, only it is kept, with a `PAD_S` margin. A lone "Yes." after a quiet stretch judged whole was muted 7 times in 10; this keeps the word 9 times in 10 (Daniel's "No." scored 0.16). A sub-second blip of noise that passes on its own (4 of 82 noise chunks with gate speech, 0.21–0.23) keeps just the blip, where keeping its chunk would keep 9–14 s of converted street louder than the speech. — Cost if wrong: a word's edges past the margin are cut.
  - A muted chunk is listed (and warned about) only if the gate heard speech in it: a pause that comes out as converted hiss is muted without a warning that would point at it.
  - A take left with under `MIN_SPEECH_S` (1 s) of speech in the voice ends `no_speech`, as a take with less speech does: every no-speech take measured ends there (at most 0.58 s left). — Cost if wrong: a take whose only voice-like part is under a second is refused.
  - 0.2 is the best floor on the data: at 0.15, 2 of 30 noise takes get through; at 0.22, 3 of 10 lone words are muted.
  - Not added: skipping the check on chunks under 3 s. A short chunk is also where a take ends, where 2 s of street garble would then be kept; what it would save (a 1.6–2.6 s take of speech in 0 dB crowd babble) is the babble overlap below.
- **Known limits.** Crowd babble and sung music can pass the check (they are voices); a single short word after a long quiet stretch can still be muted (1 in 10 measured, and the result says so); a long pause comes out as digital silence where the check mutes it; with removal off, a street recording minutes long can keep a few sub-second blips (about 0.5 s a minute measured with a cloned voice), and passes once they add up to a second. Whispered takes convert into the voice and pass (0.39–0.57, macOS's Whisper voice).
- **Real-model tests:** all 8 of `test_changer.py` pass (2 min), street noise with removal off now ending `no_speech`.
- **Race fix (jobs.py, all jobs):** a stopped job deletes its lost files (the upload) before it writes its final status, for errors, cancels, crashes and pauses alike. A page that read a failed job could find its upload still there; it showed up as a flaky `test_too_long_and_unreadable_files_end_the_job_with_an_error` under load.
- **Live locking (check 4), on the real models.** Three overlapping runs on one engine: a 79 s conversion with removal on, then a narration, an analysis, a second conversion and a design started behind it. A dub's model stage ran with a narration, a conversion, a design and a transcription behind it. Five waiting jobs and one running job were cancelled. Each waiting job started by itself when the model came free, in the order it was freed. Each cancelled waiting job ended within 0.4 s without loading a model. A conversion cancelled during Kim ended in 0.28 s, and the conversion waiting behind it started 0.01 s later. Dictate and Clone's spoken check both answered during a conversion's Kim stage (5.0 s and 1.1 s), and answered busy during a dub's model stage, as planned. The MLX cache limit read the same at idle after every run, including after cancelled and failed jobs (`no_speech`). The highest physical footprints were 7.25 GB (a conversion, with Whisper still loaded from a dictation), 8.63 GB (Design's Qwen, with Whisper still loaded) and 7.7 GB (Kim beside Chatterbox and Whisper). Data: `~/.voicestudio-spike/checks-2026-12-24/locking/`.
- **Fix (high): Narrate failed after a conversion loaded Chatterbox.** It failed with "There is no Stream(gpu, N) in current thread", and every later narration failed the same way until the model was reloaded. MLX ties an array it hasn't computed yet to the thread that made it. Chatterbox's Llama 3 RoPE keeps its frequencies in a private attribute (`_freqs`), and the load's `eval` of the parameters skips it. The Voice Changer runs only S3Gen, so those arrays stayed uncomputed in the job's thread, and a narration in a request thread could not compute them. Now `tts._backend` computes every array a model holds right after loading it (`_settle`), for every MLX backend. The other private arrays found are all small and are computed in the thread that loaded them: VoxCPM2's `_sr_boundaries`, and Whisper's `_positional_embedding` and `_mask`. Tests: `test_a_model_loaded_in_one_thread_runs_in_another` (fast) and `test_real_narration_in_another_thread_runs_on_the_model_a_conversion_loaded` (real models).
- **Fix (medium): a waiting text named the wrong job.** For example, an analysis said "Waiting for another analysis to finish" for 7 s while a conversion held the model. A job that got the model cleared its own waiting text before it named itself the holder, and a waiter that read the name in that gap got the last holder's name. Now `tts.turn` names the holder first. Narrate, the Voice Changer and Design all use it.
- **Fix (low): waiting texts went stale.** A conversion said "Waiting for another conversion to finish" for 35 s while Analyze & Clone and then Design held the model. Each waiter wrote its text once. Now `tts.take` reads the holder again every 0.25 s and rewrites the text when it changes. Transcribe and Analyze wait the same way.
- **Fix (low): Dictate answered busy behind a conversion.** Dictate and Clone's spoken check answered busy during a conversion once an analysis was waiting behind it, but the plan keeps Dictate free during a conversion. The analysis took `models.analyzing` and then waited for the model while holding it. `analyze._alone` now takes the model lock first, so an analysis that is only waiting holds nothing that Dictate checks.
- **Not checked:**
  - Whether two speech models are briefly loaded at once while switching between them. The sampler saw 6.8–7.4 GB of active MLX memory at the two switches, against about 4.5 GB steady.
  - A designed voice's model reused by a later design in another thread. The settle covers every MLX backend.
  - The waiting texts on the real page, and how VoiceOver reads them.
