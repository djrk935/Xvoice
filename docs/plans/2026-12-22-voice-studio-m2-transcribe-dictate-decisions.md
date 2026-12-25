# Milestone 2 (Transcribe + Dictate) — decisions and deferred items

Recorded 2026-12-22 from the build/review workflow. Every decision the builders made that the contract did not fix, what was left unverified, and every minor review finding left for later.

## Rulings — Backend

- **Silence gate:** if no 0.1 s frame is louder than −45 dBFS, the result is empty text and the model never runs. Measured with the real model: Whisper turbo's `no_speech_prob` is 0.0 for every segment (silence, pink noise, a 0.05 s click, speech), so `no_speech_threshold` can never fire; `hallucination_silence_threshold=2` with word timestamps still wrote "Thank you." on silence and was ~2× slower, so both stay at their defaults. If wrong: a recording quieter than −45 dBFS throughout returns empty. (The review found the gate too coarse for noise and trailing silence — see Fixed.)
- The 409 on `/api/stt` is decided by the server's count of file transcriptions (running or waiting), not `stt.busy()`, so a dictation's final request queues behind its own interim request instead of failing. If wrong: in a very narrow race a dictation waits behind a file that started in the same instant.
- The under-0.3 s rule and the silence gate live in `stt.transcribe`, so files and dictation behave alike; check order is language → model installed → decode → short/silent → lock, and short/silent clips never load the model (`language` is then the requested code, or "" for auto).
- `/api/stt` maps engine errors (`bad_language`, `model_missing`) to 400 `{error:{code,message}}` like `/api/voices`; success always carries `text`, `language`, `duration_s`.
- `/api/transcribe`: a missing or empty `language` means auto. Upload errors (400 `bad_params`, 413 `file_too_large`) are plain JSON before streaming starts; transcription errors are the final NDJSON line with status 200. The temp upload is deleted before the final line is sent.
- `_Lines`, a small `StreamingResponse` subclass, cancels the transcription however the response ends, on both Starlette disconnect paths (ASGI spec 2.3 today, the send-error path of spec 2.4). A generator `finally` also passed the tests but relies on garbage-collection timing. Cost: ~7 lines.
- Transcript formats: timestamps always show hours and are rounded to whole milliseconds first (3661.9996 s → `01:01:02,000`); empty segments are dropped and whitespace is collapsed so a blank line can't break a cue. Segment times are rounded to 3 decimals; `text` is the model's full text, stripped.
- Real-model tests make their own speech with macOS `say` (same sentences as the fixtures; Spanish with "Eddy (Spanish (Spain))") instead of reading scratch fixtures that can disappear; they skip unless `VS_TEST_MODELS_DIR` is set and `say` exists. `test_server.py` imports shared fixtures from `test_stt.py`.
- `stt` is imported at the top of `server.py` (registering `stt.languages` and `models.*`); mlx-whisper itself loads lazily (~2 s).

## Rulings — Pages

- Transcribe uploads with `XMLHttpRequest` (fetch can't report upload progress), parses NDJSON from the growing `responseText`, and Cancel calls `xhr.abort()`, which closes the connection so the server cancels.
- Hold-Space is ignored while focus is in a text field and on other buttons, links and selects (Space already activates them). On Record itself, Space is hold-to-talk and Enter toggles. If wrong: keyboard users who expect Space to toggle the focused Record button use Enter.
- A file the browser can't play (AIFF in Chrome) gets a one-line note; the player is hidden and timestamps become plain text. No custom Web Audio player: Chrome can't decode AIFF either, and a custom player would lose video. If wrong: AIFF sources can't be played on this page in Chrome.
- A microphone that disappears mid-take stops the take, transcribes what was recorded, and says so.
- Busy wording: "Transcribe is busy with a file. Dictate works again as soon as it's done." — after Cancel the engine holds the lock until the next 30 s window (~10 s).
- If the engine reports `model_missing` during an interim request, the take still sends its final request (one wasted local request; correct end state).
- Replacing an unsaved transcript and clearing the history use the existing confirm dialog (red solid button, safe button focused first); DESIGN.md lists both.
- Layout: notices and the Dictate banner share the 760 px column; the stage label sits before the bar ("Transcribing ▬ 16%"); the Dictate language menu keeps its natural width.
- Browser checks ran in isolated tabs of an automated Chromium browser with a fake microphone (an AudioContext playing a base64 WAV inlined into a generated harness script, because the browser's script sandbox has no file access).

## Unverified

- Long files: the whole file is decoded into RAM as float32 (~230 MB per hour of audio) before Whisper builds its spectrogram, so the 500 MB byte cap does not bound memory (see Fixed for what the review changed).
- The ffmpeg decode can't be cancelled and has no timeout; a disconnect during decoding is noticed at the first 30 s window. (Fixed: see Fixed.)
- mlx-whisper sends a zero-frame update at the end, so a run can emit two 1.0 progress lines (harmless).
- The noise gate was checked against synthetic silence, `say` speech and the reviewers' noise cases — not a real microphone in a real room with the browser's auto-gain.
- Pages: no real file over 500 MB in the browser; Dictate tested with a fake microphone and simulated permission/device errors, not the real permission prompt; Chromium only (Safari, Firefox untested — Firefox may object when the microphone's rate differs from the page's AudioContext); upload progress on a slow link; the 200-item history cap; real VoiceOver output (only live-region roles and attributes were checked).

## Deferred minor findings (reproduced by reviewers, not fixed)

- Music or a tone can come back as a punctuation-only transcript (`clean()` drops only whitespace-only segments), which hides "No speech found" (transcript.py:4).
- `test_real_silence_does_not_hallucinate` never reaches the model: digital-zero silence is rejected by the gate first, so it repeats the gate test (test_stt.py:330).
- The Transcribe run row doesn't wrap; a long stage message ("Waiting for another transcription to finish") widens the page on narrow windows (style.css:337).
- Space on a focused Record button can't stop a take that was started by click or Enter (app.js:759).
- Two dictations in the same minute give history buttons identical accessible names ("Copy, 1:21 PM") (app.js:795).
- `/api/stt`: a WAV whose chunk size runs past the RIFF size raises `RuntimeError` in `wave` and escapes as a bare 500 (server.py:240).
- An unexpected exception's text — which can contain an absolute path with the macOS user name — is shown verbatim on the page (server.py:214).
- Ctrl-C waits for an open transcription to finish before the server exits (server.py:222).
- A cancelled upload logs "ERROR: Exception in ASGI application" (`ClientDisconnect` not caught in `_receive_file`) (server.py:147). Fixed 2026-12-24: see the M7 check batch results.
- A made-up segment on the last word's decay is kept when the audio ends within about 0.1 s of that word. A Russian design take, transcribed by a check, came back ending "Продолжение следует..." ("To be continued..."): 3 of its 5.6 frames heard, 3 needed (stt.py:153). Asking 2/3 of the frames heard under 0.5 s would drop it and keep "Sí." (4 of 4.7), but the rule is shared by Transcribe, Dub, Analyze & Clone and dictation: tune it in an stt pass, with no jump at 0.5 s, against the real-model tests.

## Fixed (critical/important, each with a failing test or browser repro first)

Eight confirmed findings (19 in all: 9 critical/important, 10 minor), fixed in one pass. Each new test was seen failing on the old code first.

- **Transcript player blocked (critical; two reviewers found it):** the CSP had no `media-src`, so the player couldn't load the chosen file from its `blob:` URL, and clicking a timestamp couldn't seek. `NO_FRAMING` now adds `media-src 'self' blob:`. Only the page itself can make blob: URLs. Server test red→green. In the browser, "Play from 0:08" moved playback to 8.6 s.
- **Dictation history lost across tabs (critical):** every add, delete or clear now re-reads storage first, and a `storage` listener redraws the list in the other tabs. Focus returns to the same item's button, or to the History heading if the item is gone. The loss was first reproduced in two tabs.
- **Made-up words over noise, tones and trailing silence (three findings):** a numpy speech detector (`stt._speech`, about 25 lines, no new dependency) replaces the −45 dBFS loudness gate. Sound counts as speech when all of these hold:
  - it is louder than −45 dBFS;
  - it rises 10 dB over the floor in at least 4 of 16 bands;
  - it isn't flat like white or pink noise;
  - it lasts 3 frames or more (96 ms).

  Fans, pink noise, tones, melodies, chords, noise bursts and clicks measure 0 s of speech, so the model never runs for them. The gate is now "any speech detected", because macOS saying "Sí." measures only 0.26 s. The under-0.3 s rule stays. There is no text blocklist: a real "thank you" must survive.
- **Segment rule:** a Whisper segment is kept only if it covers at least 0.1 s of detected speech, plus a tenth of its length, capped at 0.25 s. The cap exists because Whisper gave "Yes." the span 0:00–0:12.38 after 12 s of silence. Segments are cut at the end of the audio, and punctuation-only segments are dropped. If wrong: a made-up segment that overlaps 0.25 s or more of real speech is kept.
- **The 500 MB cap didn't bound memory:**
  - ffmpeg output is read as it arrives, into a preallocated buffer whose pages are committed only once written.
  - A cancel stops the decode within 1 MB.
  - Files over 4 h return a new error code, `too_long`, with a plain message on the page.
  - A hung ffmpeg is killed after 600 s and reports `unreadable_audio`.
  - Whisper gets chunks of at most 600 s, each cut at the quietest frame in the 30 s before the limit, with one progress bar across all chunks.

  In the browser, a 4 h 1 min file showed the too-long message after about 11 s. If wrong: 4–5 h files that used to work now fail.
- **GPU cache never freed:** `mx.synchronize()` then `mx.clear_cache()` after every transcription; `clear_cache` alone left the cache full. The real-model test checks that the cache reads 0 bytes afterwards.
- **Automatic language detection used only the first 30 s:** it now uses the 30 s holding the most speech, then passes that language to every chunk. Spanish after a 31 s quiet intro, or after a 30 s chord intro, stays Spanish.
- The server's disconnect test now accepts 0 or 1 Whisper windows before stopping, because a cancel can now stop the work while the file is still being read.

Unverified after the fix pass:
- **Real-world non-speech:** not measured. This covers music with sustained harmonics, chimes, applause, coughs and barks.
- **Real microphone:** only a fake one was used (a TTS file streamed at 48 kHz). Quick human one-word takes were not tried.
- **Long files:** chunking past 10 minutes with the real model was not run; it ran on the fake model with `CHUNK_S=60`.
- **Slow files:** whether 600 s is enough to decode very large or slow-to-read video was not measured.
- **Overlapping made-up segments:** no test covers a made-up segment that overlaps 0.25 s or more of real speech; that case was never observed.

## Orchestrator fixes after the merge

- `Cache-Control: no-cache` on `/static/*`, so a browser revalidates and never runs a stale `app.js` after an update (raised by the pages builder; no reviewer graded it).
- WebVTT cue text escapes `&`, `<` and `>` — re-graded from minor: "Q&A" or "R&D" in speech is common, and strict VTT parsers reject a bare `&`.
- The stdio entry point imports `stt`, so `stt.languages` exists over stdio for the future Mac app (raised by the backend builder as unverified).
- **Whisper decodes greedily only (`temperature=0.0`).** Found by the orchestrator after the merge: a real-model test failed in about 3 of 10 full model-suite runs and never alone. One failing transcript read "hello OF and then it rests…", with real speech lost. Two causes stack:
  - Repeated speech fails Whisper's anti-loop check at every temperature: compression ratio 2.69, threshold 2.4. Whisper then keeps its last try, the T = 1.0 sample.
  - mlx-whisper 0.4.3 compiles its sampler (`@mx.compile`) without the random state, so the noise is drawn once per process and added at every step. Given a flat distribution it returned token 299 on every draw, even after reseeding.

  Some processes' noise boosted a few unrelated tokens. Greedy decoding never samples, so the transcript no longer depends on the process. `test_real_repeated_speech_is_never_sampled` fails if Whisper ever samples (red→green). After the fix, the full model suite passed 6 of 6 runs (16/16 each), about 38 s a run instead of 51 s. If wrong: a window where greedy decoding loops keeps the loop instead of a retry. Because `condition_on_previous_text=False`, a loop can't carry into the next window.
