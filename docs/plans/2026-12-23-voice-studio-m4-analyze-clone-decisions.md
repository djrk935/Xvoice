# Milestone 4 (Analyze & Clone) — decisions and deferred items

Recorded 2026-12-23 from the build/review workflow. Every decision the builders made that the plan did not fix, what they measured, how each review finding was handled, what was left unverified, and what the plan left out of M4. User decision behind the separator: "Use Kim for now" (re-checked before any public release; see Licence notes).

## Rulings — Engine

- Speaker language: every speaker gets the file's language. Why: `stt.transcribe` reports one language per file, and the plan names this as the fallback. Cost if wrong: in a two-language file the second-language speaker is labelled wrong, and their units are dropped by the language check at pick time. Superseded in the second review: each speaker gets their own language, and the cost was worse than stated here (the main talker could be the one mislabelled).
- Rate sub-score: a unit's speaking rate counts the whole-file transcript's words that fall inside it, split pro rata (characters for ja/zh). Why: the plan runs no Whisper pass per unit during analysis. Cost if wrong: rate weighs only 0.05, so ranking barely moves.
- A unit with no measurable pause gets its speaker's median offset_drop. A speaker with none at all gets 10 dB, which makes the reverb sub-score 0 (floored at 0.05). Why: the spike did this. Cost: quality reads low for speakers who never pause; ranking within a speaker is unaffected.
- Speaker ids are integers 1..N, ranked by talk time, so list order equals the preselection. A transcript segment's `speaker` is that integer, or null when no speaker overlaps it. Cost: the page must use these integers.
- `progress` is overall progress, 0 to 1, weighted by measured stage time (decode .02, separate .74, speakers .02, transcribe .17, score .05); `stage` names the current stage. analysis.json is written at most twice a second. Cost: progress per stage has to be derived from these weights.
- Gated units carry one reason: `short`, `purity`, `speaker_check` (cosine to the speaker's centroid < 0.742) or `other_speaker`. Only the first failing gate is shown.
- Assembly extends with clean units up to 20 s, as the plan says (the spike stopped at 15 s). The fill to 10 s skips any unit that would push the total past 20 s. Units come back in time order. Cost: references can run longer than in the spike. Superseded in the second review: the head comes first, then the other units best first, as in the spike.
- Per-unit Whisper at pick time is capped at 12 calls (plan: about 10); units still unchecked at the cap are not used. Whisper is unloaded after each auto-pick and after the transcribe stage, so one model is in memory at a time. Cost: the Transcribe page reloads Whisper on its next use.
- Units chosen by the user skip the Whisper filter. Why: an explicit choice is never dropped silently. Instead a warning is added when a span is not inside one of the speaker's passing units, or when the file is flagged as clipped. Overlapping spans are refused (`bad_params`). Second review: spans under 0.5 s are refused too, and the order given is kept.
- Before the job, TTS is unloaded under `tts._lock`, so the job waits for a synthesis already running. Cost: a narration started during an analysis is not blocked and could load TTS beside Kim. Superseded in the second fix pass: each stage now runs alone (`_alone`).
- A job left queued or running by a stopped server reads as status `error`, code `interrupted`. It is computed when read and never written back. Why: the upload is already gone, so the job can't resume.
- Deleting a running analysis cancels it; its thread moves the folder to the trash (as `analysis-<id>`) once it stops. A cancelled job keeps its partial stem.wav until it is deleted or reaches 7 days. Second review: `analyze.list` leaves such a job out as soon as it is deleted.
- The original upload and the decoded mixture are deleted when the job ends. Beyond the contract, analysis.json also stores `bg_snr_db` and `region` per unit, a top-level `language`, and `pick`.
- Decode passes `-t 3601` to ffmpeg, so a file over 60 minutes is rejected (`too_long`) without decoding all of it. Under 0.1 s of audio counts as `unreadable_audio`.
- `POST /api/analyze` checks for missing models (409) before reading the upload; the upload limit is 4 GB.
- `_receive_file` now also returns the multipart file name as `fields["filename"]`, and takes the size limit and its message as parameters (default still `MAX_UPLOAD`, looked up at call time so tests can change it). Cost: the page must send the file field and nothing else named `filename`.
- `narrate._trash` and `trash_old` take a folder and a name prefix, so Narrate and Analyze share the 7-day clean-up. `analyze.trash_old()` runs at server start.
- `__main__.py` imports `analyze`, so `analyze.*` is reachable over stdio (M3 missed this for Narrate and Clone).
- Manifest: `ModelSpec.repo` may be `None` (no Hub download), and an extra whose URL is not a .zip is checksum-checked and saved as `<id>/<folder>/<basename>`. The CAM++ file goes in folder `onnx` (`campplus-voxceleb/onnx/<basename>`). Display names: "Voice separator (Kim Mel-RoFormer)", "Speaker finder (Nemotron-3 Diarization)", "Speaker check (CAM++)".
- soundfile, pyloudnorm and scipy are used directly, but arrive only as locked dependencies of chatterbox-tts and librosa; no new direct dependency was added beyond `sherpa-onnx==2.0.4`. Cost if wrong: dropping chatterbox would need them added explicitly.
- pick.wav is 44.1 kHz 16-bit at −27 LUFS (clipped to ±1); `library.import_voice` converts it to 24 kHz as for any import.

## Rulings — Web page

- Transcript export is three link-buttons (TXT, SRT, VTT), not the plan's menu. Why: DESIGN.md already says "Export as three buttons, not a menu", and the server names the download, so plain links work without script. Cost: a failed download (analysis deleted meanwhile) shows only the browser's error, not an in-page message.
- Choosing or dropping a file enables an Analyze button, as on Transcribe; a drop never starts the job by itself. Why: consistency, and a 16-minute job never starts from a stray drop. Cost: one extra click.
- The "About N for this file" estimate (0.55 × length) appears in the running panel once the file is decoded. Why: the length isn't known before. Cost: no estimate before upload.
- Speakers are told apart by six new colour tokens (`--spk-1` to `--spk-6`, light and dark; speaker 7 reuses 1), used only as dots beside "Speaker N"; text stays in the neutral inks. Added to DESIGN.md. Why: the plan says "speaker-coloured", and the design system keeps amber for state and red for errors. Cost: hue alone separates speakers at a glance; contrast was chosen at 3:1 or more but not measured.
- The page shares Narrate's single audio element and play buttons (keys starting `a:`); leaving Analyze or Narrate pauses it. Why: one player per screen. Cost: none seen.
- Reopening a finished analysis restores its saved pick by calling `analyze.pick` again with those segments (no Whisper; same pick.wav). Switching speaker runs a fresh auto-pick. Cost: going back to a speaker loses its manual edits.
- `analyze.pick` calls go one at a time; a call whose choice changed before its turn is skipped, and Save stays off until the latest choice is assembled. Why: every pick rewrites one pick.wav. Cost: a slow auto-pick delays the next change. Superseded in the second review: a call already sent is aborted when the speaker or the segments change.
- Only passing segments can be added (the plan's Add list), best first. A speaker without enough clean speech gets an explanation and no segments or Save. If the auto-pick fails with `not_enough_speech`, the page says so and lets the user build 10–30 s from the Add list. Cost: a segment that failed a check can't be chosen by hand.
- Remove and Add move keyboard focus to that segment's button in its new list, so the focused button undoes the move; the status toast announces the action and the new total.
- Recent analyses: done, queued and running rows link to `#/analyze/<id>`; cancelled and failed rows show only their status. Every row has Move to Trash, confirmed in the existing dialog (safe button focused first). Why: the files hold people's voices.
- Coming back to Analyze shows the analysis last on screen (id kept in memory and put back in the URL); "Analyze another file" clears it. An upload that finishes while the person is elsewhere shows on return. Polling stops while the page is hidden: every 1 s while running, 3 s retries when the engine doesn't answer. Superseded in the second review: only coming back from another tool restores it, so browser Back reaches the drop zone.
- Transcript times are plain text, not play buttons. Why: the upload is deleted after decoding, and snippets and segment rows already play the voice. Cost: a transcript line can't be played directly.
- Models page: sizes use the existing `bytes()` helper (MB under 1 GB), because CAM++ read "0.0 GB". "openmdw-1.1" is written "OpenMDW 1.1". Whisper's line now names Analyze & Clone. The three new models share the line "Voices apart from noise, and who speaks when · Analyze & Clone".
- The Name field starts empty. Language chips are preset to the detected language; if it isn't one of the 11 built-in chips, a chip is added with Whisper's name for it (the library accepts any 2-letter code; see the deferred `yue`/`haw` minor). Superseded in the second fix pass: only codes the library accepts.
- "This recording may be clipped" shows on each speaker card, as the plan says, and is not repeated under the chosen segments.
- The Coming soon panel's "import a clip instead" line and button are gone (Analyze was their only user); DESIGN.md matches.
- Clone's step marking moved into a shared `markSteps(ol, index)`, which the Analyze stage row also uses. Clone was checked to behave as before.

## Measurements

### Engine

- The three models were installed from the spike folders into the real models dir (the CAM++ checksum matches the manifest), with `.complete` markers. Nothing was downloaded.
- Real models, a 78 s macOS `say` conversation (Samantha about 70% of the talk time, Daniel the rest, over a synthetic music bed): analysed in 40 s; 2 speakers; the main talker first and preselected with 49.6 s of talk; auto-pick 11.8 s with no unit overlapping the other speaker's turns. Save gave an "uploaded" voice, and the transcript contains "chair".
- Offline (proxy to 127.0.0.1:9, fresh HOME, `HF_HUB_OFFLINE=1`): 2 speakers, a 10–20 s pick, and nothing from Hugging Face written to HOME.
- Streamed Kim matches in-memory Kim within 1e-6 on a 14 s clip.

### Web page

Real models in an automated Chromium browser on port 8791, with a 36 s, 0.3 MB two-speaker test video (two macOS voices plus pink noise).

- Stages ran Reading → Separating → Transcribing → Scoring. Finding speakers takes under a second, so the 1 s poll never showed it.
- A real page reload during separation reopened the job at 39% and ran on to the result.
- 2 speakers: Speaker 1 preselected (0:25 of speech, Quality 84); Speaker 2 (0:07) showed "Not enough clean speech to clone" and no Save. Auto-pick 16.4 s.
- A snippet played to the end (2.13 s). The joined reference, after edits, played 11.33 s, its button switching to Pause and back.
- Remove and Add update the total and rebuild the reference. Under 10 s the rule turns red and the reference and Save switch off. Add works with Enter.
- Save stayed off until the permission box was ticked (by keyboard). It saved "Workshop host": 11.3 s, English, Uploaded badge in the Library. Without the tick the server answers 400 `consent_required`.
- SRT export downloaded `twospeakers.srt`; all three formats carry "Speaker N:" prefixes and the right file names.
- Cancel showed "Cancelling…" and the job stopped in about 1.8 s; the page returned to the drop zone with "Analysis cancelled.", the list showed Cancelled, and Move to Trash put it in the trash folder.
- An unknown id returns to the drop zone with a plain message. With no models (a second server on 8792) the notice listed all four models, Analyze was off, and an upload got 409 `model_missing`.
- Focus rings show on the speaker card (radio focused), snippet buttons and Save; arrow keys switch speakers.
- 390 px wide: no sideways scroll, and the layout stacks. Clone's step row, Narrate's play button and the Soon pages still work. No console errors.
- Both test servers were stopped and the browser's test files removed.

### Fix pass

- Reviewer's case, before the fix: 14 s of speech with one 0.1 s pause split into (0.0, 7.108) and (6.958, 14.084), overlapping by 0.15 s.
- Failing tests first: `uv run pytest -q tests/test_analyze.py -k "units_keep_clear or pick_other_than or nobody_waits or save_"` → 3 failed, 6 passed, 72 deselected (overlap 7.108 ≠ 6.958; save returned 201 instead of 409; an abandoned pick replaced the current one).
- Real models after the fix: a 78.2 s talk analysed in 40.3 s, then picked and saved with the new `speaker`/`units` body.

### Final test runs

Run from `engine/`. Real-model runs use `VS_TEST_MODELS_DIR="$HOME/Library/Application Support/VoiceStudio/models"`.

- Engine build: default suite 551 passed, 35 skipped in 39.03 s. Real-model suite 35 passed, 551 deselected, 19 warnings in 713.77 s (before a final layout-only edit to analyze.py and test_analyze.py); after it, `-m model tests/test_analyze.py` 3 passed, 76 deselected in 183.16 s.
- Web page: default suite 551 passed, 35 skipped in 36.58 s; `node --check` on app.js ok. Real-model suite not re-run (no engine change).
- Fix pass (final state): `tests/test_analyze.py` 78 passed, 3 skipped in 20.97 s; default suite 553 passed, 35 skipped in 37.38 s; real-model suite 35 passed, 553 deselected, 19 warnings in 689.06 s.
- Second fix pass: default suite 561 passed, 35 skipped in 41.01 s; real-model suite 35 passed, 561 deselected, 19 warnings in 664.69 s.
- Second review (final state): default suite 592 passed, 36 skipped in 46.52 s; real-model suite 36 passed, 592 deselected, 19 warnings in 774.33 s; `node --check` on app.js ok.

## Review findings and how each was handled

Eight findings: two important, both fixed after a failing test; six minor, deferred and then fixed in the second fix pass (see Second review). Nothing is committed.

- **Split units overlapped (important; analyze.py `_units`):** a speech run over 12 s was split at a frame, and both halves got the 0.05 s / 0.10 s padding, so they overlapped by 0.15 s. The auto-pick often took both, pick.wav repeated about 130 ms, and any later explicit pick (an Add, a Remove, or a reload restoring the pick) failed `_check_spans` with "Chosen segments may not overlap." Save then stayed off for good. Long continuous speech (podcasts, lectures) hits this often. **Fixed:** padding travels with each piece; a split half keeps the outer padding and gets none at the cut, so halves meet exactly. Unsplit runs are at least 0.25 s apart, more than the 0.15 s of padding. Test: the units test now checks the reviewer's 14 s case, and `_check_spans` accepts both halves.
- **Save could store the wrong voice (important; analyze.py pick/save, server.py, app.js):** `save()` imported whatever pick.wav was on disk. An `analyze.pick` left running by a reloaded or closed page (or a second tab) could overwrite it after the page showed another speaker as ready, so the Library got the wrong person's voice. **Fixed:** Save sends the pick the page shows (`speaker`, `units`); under a new lock (`_picked`) the server compares them with analysis.json's `pick` and answers 409 `pick_changed` if they differ, saving nothing. `pick()` writes pick.wav, swaps it in and records `pick` under the same lock, and checks `emit.cancelled()` just before writing, so a pick whose page is gone raises `cancelled` and leaves pick.wav alone. On `pick_changed` the page re-picks its own units and says "These segments were changed in another window, so they've been joined again here. Listen, then save."; Save stays off until that finishes. Tests: `test_save_refuses_a_pick_other_than_the_one_the_page_shows` (409, no voice, then 201 with the matching pick) and `test_a_pick_nobody_waits_for_leaves_the_current_one`. The test `save` helper now sends the current pick, as the page does. The plan's save API line was updated to match.

### Rulings — Fix pass

- The overlap is fixed in `_units`, not by running `_check_spans` on the auto-pick. Why: overlapping units were the cause; a check would only turn bad output into an error. Cost if wrong: none expected.
- No migration for analyses made before the fix. Why: M4 is unreleased, so no user has an analysis.json with overlapping units. Cost if wrong: such an analysis fails to re-pick until it is analysed again.
- Save names the pick it shows and the server compares, rather than queuing picks per analysis. Why: a queue alone still saves the wrong voice with two tabs open (last pick wins); the comparison covers both tabs and abandoned picks. Cost if wrong: a save without `speaker`/`units` gets 409 `pick_changed`; this page is the only client.
- The save body grows from the plan's `{name, languages, consent}` to add required `speaker` and `units`, plus 409 `pick_changed`. Why: save has no other way to know what the user was shown. Cost: any other caller must send the pick it shows.
- One global lock (`_picked`) covers pick's write-and-record and save's check-and-import. Why: smallest change; the locked work is at most 30 s of audio to write or convert. Cost: saves and picks on different analyses wait briefly for each other.
- `pick()` checks `emit.cancelled()` only right before writing, not between Whisper calls. Why: that one check keeps an abandoned pick from replacing what is auditioned and saved. Cost: an abandoned auto-pick still runs up to about 30 s of Whisper work nobody waits for. Superseded in the second review: the auto-pick also stops between Whisper calls once its page is gone.
- On `pick_changed` the page re-picks automatically and asks the user to listen again. Why: otherwise every retry fails the same way until a segment changes. Cost: one extra pick call.

## Deferred minors

None open. The six minors deferred from the first review were all fixed in the second fix pass; each is listed, with what was done, under Second review. The second review's own findings were all fixed (same section).

## Second fix pass (the six deferred minors)

Each fix has a test that failed first, except the two page-only ones (no JavaScript tests in this repo), which were checked in a browser. Red run: `uv run pytest -q tests/test_analyze.py tests/test_models.py -k "waits or stage or scoring_stops or cut_short or busy_while or pinned"` → 9 failed, 4 passed (an analysis waiting for Narrate never left `with tts._lock`; TTS was unloaded once and Whisper not at all before Kim; Nemotron and CAM++ ran without either unloaded; the auto-pick never said it waited; `synthesize()` had no `waiting`; Whisper loaded beside Kim; CAM++ embedded every unit after a cancel; a cut-short upload and an interrupted job's `upload`/`mix.wav` stayed; dictation was not refused; the Kim licence lacked "GPL-3.0"). Green: 13 passed.

### Rulings — Second fix pass

- **One heavy model at a time (fix 3):** no new lock for TTS or Whisper. Each Analyze & Clone stage that loads a model (Kim, Nemotron, Whisper, CAM++ scoring, and the auto-pick's Whisper) runs inside `analyze._alone`, which takes `models.analyzing`, then `tts._lock`, then `stt._lock`, waiting cancellably (0.25 s polls) on each, then unloads TTS (`tts._unload`) and Whisper (`_free_whisper`). Synthesis and transcription keep holding only their own lock, so neither runs, nor keeps its model loaded, beside a stage, and a stage never starts beside them. Why: the smallest change that covers both directions with the locks already there; TTS and Whisper still run side by side as before (`test_does_not_wait_for_a_transcription` still holds). Cost: a Kim stage on a 60 min file holds Narrate and Transcribe for its length (about 25 min); they wait and say so, and can be cancelled.
- Lock order, everywhere: `analyze._run` → `models.analyzing` → `tts._lock` → `stt._lock` → `analyze._lock` (analysis.json). `_picked` is taken only after a pick's stage has ended, and save holds only `_picked` (the library never touches TTS or Whisper). Only `_alone` holds more than one of the model locks, so no cycle.
- Whisper's lock is now an `RLock`: a stage holds it while it runs Whisper itself (`stt.transcribe`, `_whisper_unit`, `_free_whisper` re-enter). `stt.busy()` tries the lock instead of `locked()`, which `RLock` lacks on Python 3.12. Cost: `busy()` called from the holding thread says False; only other threads call it.
- `models.analyzing` lives in models.py, the module TTS, Whisper and Analyze all import, so `tts` and `stt` can name what they wait for without importing `analyze` (which imports them).
- Each stage takes the locks on its own, so a narration or a transcription waiting on a stage runs between stages, and the next stage then waits for it. Measured below. `mx.set_cache_limit(0)` still spans the whole job, so a narration between stages runs with MLX's cache off.
- What waiting looks like: analysis.json gains `waiting` ("Waiting for Narrate to finish", "Waiting for a transcription to finish", "Waiting for another analysis to finish", or null), shown in place of the stage name. An auto-pick sends it as a progress message, shown in place of "Choosing the cleanest 10 to 20 seconds…". The second review added "Waiting for another choice of segments to finish" for an auto-pick waiting behind another pick. `tts.synthesize(waiting=)` and `stt.transcribe` say "Waiting for Analyze & Clone to finish" while a stage holds `models.analyzing`; Narrate shows it in its progress row (a regenerated paragraph's row reads "Waiting"), Transcribe in its progress row.
- Dictation and Clone's consent check answer 409 `busy` while a stage runs, as they already did while a file was transcribed: they carry no cancel, so they never queue behind minutes of work. The server message is now "A file is being transcribed or analyzed."; the three page strings say "Voice Studio is busy with a file" instead of naming Transcribe.
- **Cancel (fix 4):** waiting for a synthesis is now `_alone`'s cancellable wait. `_score` calls `progress()` before each CAM++ unit embedding (the first 30% of the score stage) and before each unit's scoring (the rest), so a cancel stops it within one unit.
- **Crash leftovers (fix 5):** `analyze.trash_old()` (server start only, when no analysis runs) now, after the 7-day sweep (first, since deleting files makes a folder look new), trashes analysis folders with no `analysis.json` and deletes `upload` and `mix.wav` from every other folder (only an interrupted job can still have them); `analysis.json` and `stem.wav` stay. Superseded in the second review: "when no analysis runs" held only inside the new process, so a second engine start could wipe a running job; the clean-up now runs only in an engine alone on the folders (engine lock).
- **Licence (fix 6):** the Kim manifest licence reads "Unclear: MIT per the MLX conversion's LICENSE file, but GPL-3.0 per the weights author's June 2025 tag (noted in mlx-audio); training data non-commercial. Re-check before release." The Models page shows it as written.
- **Consent (fix 1):** `anChoose()` clears the permission tick. It runs on every speaker change and every rebuild of the speaker list, so the tick never carries to another person. The re-pick after `pick_changed` keeps it: same speaker, same segments.
- **Language chips (fix 2):** only codes the library accepts are offered or ticked. Whisper's only codes that aren't two letters are `yue` and `haw`: Cantonese is ticked as Chinese (`zh`, its ISO 639-1 macrolanguage); Hawaiian has no two-letter code, so nothing is ticked and the person chooses. The speaker card still names the language Whisper heard.
- **uv.lock:** left as it is. Re-locking the committed lock against the current pyproject with this repo's uv (0.14.0, `uv lock --offline`) gives exactly the working tree's lock. The two lines are removals, not additions: the nvidia-cufft-cu12 → nvidia-nvjitlink-cu12 dependency entry and pandas' `tzdata; python_version < '0'` marker (a marker that can never be true) were written by an earlier uv and this uv drops them. They do not come back.

### Measurements — Second fix pass

Real models, server on port 8790 (throwaway voices/renders/trash folders), automated browser, a 50 s two-speaker file (macOS Samantha and Daniel, about 24 s and 22 s of speech, pink noise underneath).

- A narration started during separation showed "Waiting for Analyze & Clone to finish". When separation ended the narration ran (TTS loaded) while the analysis showed "Waiting for Narrate to finish" for 5 s, then the analysis went on and finished (2 speakers, both with enough speech); the narration finished too.
- Consent: name typed, tick on, Save on for Speaker 1; choosing Speaker 2 cleared the tick and Save stayed off once Speaker 2's pick (13.3 s) was ready.
- `pick_changed`: tab 1 showed Speaker 2 with the tick on; tab 2 opened the analysis (its restore kept Speaker 2's pick) and chose Speaker 1 (auto-pick, 17.1 s), then removed a segment. Save in tab 1 got 409 and showed "These segments were changed in another window, so they've been joined again here. Listen, then save."; Save and the reference play button went off while the re-pick ran (about 40 ms) and came back. The engine's pick was Speaker 2's units again, and the next Save gave "Guest speaker", 13.3 s, Uploaded, in the Library. Only the expected 409 errors in the console.
- Chips (by calling the page's `anChoose` with the detected language changed): `yue` → Chinese ticked, no `yue` chip; `haw` → nothing ticked, no `haw` chip; `en` → English ticked. The tick was cleared each time.
- The Kim licence shows in full on the Models page at 1100 px, wrapping in its column; no sideways scroll.
- The server was stopped afterwards; the test files stayed outside the repo.
- Final runs: default suite 561 passed, 35 skipped in 41.01 s; real-model suite 35 passed, 561 deselected, 19 warnings in 664.69 s; `node --check` on app.js ok.

## Second review

A second review ran after the second fix pass. It covered the six deferred minors, then found 18 more issues: 17 confirmed (four important, 13 minor) and one refuted. All 17 were fixed; nothing was left open. Four of them (the scoring ones, marked "no verdict" below) were not re-checked by a verifier and were treated as real if a failing test or a mutation run showed them. Nothing is committed.

### The six deferred minors and what was done

Line numbers as first reviewed. Each fix and its ruling are in Second fix pass (above).

- **Consent (app.js:1898):** switching speaker kept the permission box ticked, so Save came on for the second person with no confirmation. **Fixed:** `anChoose()` clears the tick on every speaker change and every rebuild of the speaker list. Checked in the browser.
- **Language chips (app.js:1906):** Whisper's `yue` and `haw` were added and pre-ticked, but the library accepts only two-letter codes, so Save failed with `bad_language` for a language the app chose itself. **Fixed:** only two-letter codes are offered or ticked; Cantonese ticks Chinese (`zh`), Hawaiian ticks nothing. Checked in the browser by calling `anChoose` with a changed language.
- **One model at a time (analyze.py:595):** a narration could reload TTS mid-job, and a pick's Whisper could run beside Kim or Nemotron, so an 8 GB Mac could swap. **Fixed:** each model-loading stage runs inside `_alone` (`models.analyzing`, then the TTS lock, then the Whisper lock, then both models unloaded). Narrate and Transcribe wait and say "Waiting for Analyze & Clone to finish"; dictation and Clone's consent check get 409 `busy`. Tested with fakes, and seen working with real models.
- **Cancel (analyze.py:167):** Cancel was not checked while waiting for a synthesis, nor while CAM++ embedded every unit. **Fixed:** the wait is cancellable and `_score` checks before each embedding. Tested.
- **Crash leftovers (server.py:311):** a folder killed during upload stayed hidden for 7 days, and an interrupted job kept `upload` or `mix.wav`. **Fixed:** `trash_old()` at server start trashes folders with no `analysis.json` and deletes `upload` and `mix.wav` elsewhere, after the 7-day sweep. Tested. The second review then found this clean-up could hit a running engine's job (second engine start, below).
- **Kim licence (models.py:53):** the Models page said "MIT weights" while mlx-audio tags them GPL-3.0. **Fixed:** the manifest reads "Unclear …" and the Models page shows it in full. Kept open for release under Licence notes.

### Confirmed findings and how each was handled

- **Language did not follow the speaker (important; analyze.py:220, app.js:1911):** every speaker got the one language Whisper took from the 30 s window with the most speech, which need not be the main talker's. Seen with real models: in an English/Spanish file both speakers read Spanish, the English main talker's units all failed the language check so his auto-pick found no 10 s, the Spanish chip was ticked for him, and the transcript left out his English; a four-language meeting (Arabic, French, German, Italian) labelled everyone German. The first ruling said only the second-language speaker would pay. **Fixed:** each speaker's language is detected from their own longest turns; the file is transcribed once per language spoken, each line taken from its speaker's pass; the auto-pick checks the speaker's own language; the top-level `language` is the main talker's. Test: `test_real_analysis_gives_each_speaker_their_own_language` (real models, English and Spanish macOS voices). Browser: the cards read English and Spanish, each speaker's chip was right, the transcript read "English and Spanish", and both auto-picks worked (18.3 s and 11.9 s).
- **Reference in time order, not best part first (important, no verdict; analyze.py:598):** the TTS conditions one of its parts on the reference's first 6 s and another on its first 10 s, so the spike put the best continuous 6–12 s run (the head) first. `assemble()` sorted the units by time and `_check_spans` re-sorted any user pick, so a weaker fill unit that came earlier in the file opened the reference. That is common, since most heads are under 10 s. **Fixed:** the head comes first, then the fill and extension units, best first; the engine keeps the order of spans it is given, and the page keeps it and adds new segments at the end. Two tests that expected time order now expect the new one. Browser: the first segment is the head, and a reload keeps the order.
- **A second engine start wiped a running job (important; server.py:404):** `main()` ran the crash clean-up before binding the port, with no age limit. Running `voicestudio` again during an analysis (for example to get the page back) deleted the running job's `mix.wav`, then failed to bind and exited; the job ended with "No readable audio in that file.", blaming the person's file. An upload in flight was moved to the Trash and answered 500. Reproduced with two real servers. **Fixed:** `main()` takes a lock on `renders/.engine.lock` before cleaning; only an engine alone on the folders cleans up, and it then holds a shared lock for as long as it runs, so a second start skips the clean-up. `test_main_moves_narrations...` now ignores the lock file.
- **The unit gates were untested (important, no verdict; test_analyze.py:241):** the fake conversation never put one voice inside another's turn, so no default test reached the purity, speaker-check or other-speaker gates, the worst-3-s-window purity rule, or any sub-score ramp except background. Deleting the gates, or changing the ramps, left all 86 tests passing. **Fixed:** the gate decision moved into a small `_gate()` function; new tests cover each gate, the gate order, every sub-score's ramp, and a real purity case (another voice inside a speaker's turn). Mutation runs on a scratch copy now turn tests red for every reviewer mutation and six more.
- **Tiny or huge spans in a hand-made pick (minor; analyze.py:665):** a span shorter than one sample made the crossfade fail with an `internal` error; a whole number too large for the maths library also gave `internal`; and many spans shorter than the 20 ms crossfade slipped past the 30 s check, giving a 30.98 s reference that Save then cut at 30 s. Only a hand-made local request reaches this; the page sends units of at least 1 s. **Fixed:** each span must be at least 0.5 s, and plain range checks reject NaN, infinity and huge numbers as `bad_params`. Tested.
- **A failed job record left the upload behind (minor; analyze.py:104, server.py:315):** if writing `analysis.json` failed after an upload (a full disk), the route answered 500 and the folder kept up to 4 GB that no page could see or trash until a restart. **Fixed:** `start()` removes its job entry if it fails, and the upload route calls it inside the block that deletes the folder. Tested with a faked write error.
- **Models stayed in memory after a cancel (minor; analyze.py:218):** after a cancel during separation, Kim's weights (about 457 MB) went into MLX's cache, because the error still held them when the cache was cleared; a cancel during transcription left Whisper loaded. **Fixed:** Whisper is unloaded in a `finally` after the transcribe stage, and the job thread clears MLX's cache once its error handling has finished. Real models: after a cancel during separation, MLX holds 0 MB (it was 457 MB cached).
- **A trashed running analysis stayed listed (minor; two findings, analyze.py:761 and app.js:1789–1792):** Move to Trash on a running row said "Moved … to the Trash." but the row stayed as "Analyzing" with a working link, because the engine moves the folder only when the job stops; trying again said "Analyses are moved to the Trash after 7 days." The list was also never refreshed, so a finished job kept reading "Analyzing". **Fixed:** `analyze.list` leaves out analyses deleted while running, and Recent analyses re-reads the list every 3 s while a row is waiting or analyzing. Browser: the row disappears at once.
- **Choosing a speaker got stuck behind another analysis (minor; app.js:1966):** while another analysis held a stage, an auto-pick waited for the whole stage (58 s measured; about 25 min on a 60 min file), and the page hid the segment lists, the Add list and Save, with no way out; a new speaker choice queued behind it. **Fixed:** a pick that is out of date is aborted when the speaker or the segments change, and while an auto-pick waits for another job the Add list shows so the person can build the pick by hand. Browser: a hand-built pick finished in about 100 ms while another analysis ran.
- **Long file names ran outside the panel (minor; style.css:525):** a long name with no spaces widened the running-job heading past the panel, and at 390 px the page scrolled sideways; the toast overflowed too. **Fixed:** long names wrap in the job heading, the toast and the confirm dialog's title. Browser: no sideways scroll at 390 px.
- **Back could not leave an analysis (minor; app.js:1664):** Back to `#/analyze` restored the same analysis straight away, so the drop zone was out of reach that way. **Fixed:** only coming back from another tool restores it. Browser: Back shows the drop zone.
- **Arrow keys waited for each speaker passed (minor; app.js:1900):** each radio passed started an auto-pick, and the one in flight ran to the end; four presses took 24.8 s to settle. **Fixed:** the same abort as above. Browser: 7.4 s to settle, against 5.9 s for one speaker alone.
- **Reload during an auto-pick doubled the wait and named the wrong cause (minor; analyze.py:125):** the abandoned pick kept running Whisper, and the reloaded page waited for it while saying "Waiting for another analysis to finish", though there was none (33 s in all, against about 17 s). **Fixed:** the auto-pick stops between Whisper calls once its page is gone, and a pick waiting behind another pick says "Waiting for another choice of segments to finish". Browser: settled in 4.3 s.
- **Sung lines could reach the reference (minor, no verdict; analyze.py:626):** the pick-time Whisper check dropped the spike's ♪ test, so a unit with singing (Whisper marks sung lines with ♪) and good confidence was kept. The existing test used "♪ ♪", which has no letters and failed anyway. **Fixed:** units whose text contains ♪ are dropped. Tested.
- **The crossfade length was untested (minor, no verdict; test_analyze.py:305):** the length check compared pick.wav with a duration computed from the same audio, so a 200 ms crossfade still passed. **Fixed:** new tests check the 20 ms raised-cosine crossfade and that the reference is the units' total minus 0.02 s per join.
- **Screen-reader users got two things only by sight (minor; app.js:1875):** "Not enough clean speech to clone." was not tied to its speaker's radio button, and nothing was announced when an auto-pick was ready. **Fixed:** each speaker's warnings are linked to its radio button (`aria-describedby`), and an announcement says when the pick is ready ("Chose N s"). Checked in the page's structure, not with a screen reader.

### Refuted

- **Name kept when switching speaker (app.js:1909):** true, but not a defect: saving under the old name needs the permission box ticked again right under the Name field that shows it, keeping the name helps someone who typed it before choosing the right speaker, and a wrong name can be fixed with rename. Left as it is.

### Rulings — Second review

- **Speaker language:** each speaker's language comes from Whisper's language detection on up to 60 s of their longest turns (the 30 s with the most speech). A speaker with under 5 s of speech gets the main talker's language, because a wrong guess would cost a whole extra pass. The file is transcribed once per language; each line comes from the pass in its speaker's language, and lines with no speaker from the main pass. Cost: a two-language file runs one extra Whisper pass, about 20% more job time; a one-language file still runs one pass, now in speaker 1's detected language instead of "auto". The 5 s threshold was chosen, not measured.
- **Reference order:** the head (in time order), then the fill and extension units, best score first, as in the spike. The engine keeps the order of spans it is given, and the page adds segments at the end. Cost: the chosen-segments list reads in the order they are joined, not in time order. Saved picks in time order still restore.
- **Span limits:** each span must be at least 0.5 s. Every unit is at least 1 s, well over the 20 ms crossfade, so each join removes exactly 0.02 s and the 10–30 s check is exact. NaN, infinity and huge numbers fail the range checks.
- **Engine lock:** a lock file at `VS_RENDERS_DIR/.engine.lock`. The engine tries to take it exclusively, without waiting, to decide whether to clean up, then holds it shared for as long as it runs. An engine that can't get it skips the clean-up and still starts (and then fails to bind if the port is taken). The stdio engine takes no lock: it runs no clean-up, and nothing runs it beside a server today; a code comment says so.
- **Memory after a cancel:** the job thread clears MLX's cache at its very end without holding `models.analyzing`. `stt.transcribe` already clears it from its own thread while a synthesis may run, so this is not a new kind of overlap.
- **Upload record failure:** the route still answers 500 with no JSON body (the page shows its generic offline message). Only the leak was fixed; no disk-full message was added.
- **Who is waited for:** `_alone` takes a label for whoever holds `models.analyzing`: analysis stages are "another analysis", auto-picks "another choice of segments".
- **Hand-built pick while waiting:** the Add list shows only while the auto-pick waits for another job or pick, not while it runs its own Whisper checks. Adding a segment ends the wait.
- **Recent analyses refresh:** every 3 s, only while a row is waiting or analyzing and the drop zone is on screen. It redraws only when the list changed, and puts focus back on the same row's link or button.
- **Long names:** the confirm dialog's title overflowed the same way during the browser check, so it wraps too.
- **Gates:** the gate decision moved into `_gate(length, purity, sims, k)` so each gate can be tested directly.
- No finding was left unfixed.

### Measurements — Second review

Real models, server on port 8791 (throwaway folders), automated browser; the server was stopped afterwards.

- Two-language file (English and Spanish macOS voices): cards read English and Spanish, the right chip ticked for each, transcript "English and Spanish", auto-picks 18.3 s and 11.9 s, the head first, and a reload kept the order.
- A hand-built pick while another analysis ran: about 100 ms.
- Arrow keys across speakers: the pick in flight was aborted; 7.4 s to settle, against 5.9 s for one speaker alone (24.8 s before).
- Reload during an auto-pick: settled in 4.3 s (about 33 s before).
- Long file name at 390 px: no sideways scroll.
- Trashing a running row: the row disappears at once. Back shows the drop zone. Saving to the library still works; no console errors.
- Cancel during separation with real models: MLX active and cached memory 0 and 0 MB afterwards (0 and 457 MB before).

### Final test runs — Second review

Failing first: the new tests in `tests/test_analyze.py` gave 24 failed and 1 error before the fixes, each for the reported bug or the missing `_gate`. The coverage-only tests (ramps, the purity case, the crossfade) passed on the old code, as expected, so they were checked by mutation on a scratch copy instead; each mutation turned tests red: gates removed 5 failed, speaker-check gate 1, other-speaker gate 1, reverb ramp 1, purity ramp 1, floor ramp 1, crossfade length 2, purity best window instead of worst 1, ♪ test 1, time order 2.

- Default suite: 592 passed, 36 skipped in 46.52 s (561 passed, 35 skipped before this pass).
- Real-model suite: 36 passed, 592 deselected, 19 warnings in 774.33 s, including the new two-language test.
- `node --check` on app.js: ok.

### Not verified — Second review

In addition to the Not verified section below.

- **Languages:** the four-language meeting (Arabic, French, German, Italian) was not re-run after the fix; only an English/Spanish file made with macOS voices. Accented speakers and the 5 s threshold are unmeasured, and so is the extra transcription time on a long multilingual file (30–60 min).
- **Languages:** no real Cantonese or Hawaiian recording was analyzed; the chip check called the page's `anChoose` with a changed language.
- **Page:** no screen reader was run; `aria-describedby` and the "Chose N s" announcement were checked in the page structure and the toast only. Safari not checked; Chromium only.
- **Page:** two mouse clicks on the confirm dialog's button in the automated browser did nothing, which looks like a coordinate mismatch in the automation; keyboard and scripted clicks on the same button worked, and the trash flow then worked end to end.
- **Page:** the auto-pick's waiting message and the Narrate "regenerate" row reading "Waiting" were checked with fakes or by reading the code, not in the browser.
- **Engine:** Clone's consent check answering 409 during a stage has no test of its own; it uses the same check as dictation, which is tested.
- **Engine:** no test runs the stdio engine beside a server; it takes no engine lock, by design (rulings above).
- **Engine:** the full-disk upload case was tested with a faked write error only, not a real full disk.
- **Engine:** MLX's cache limit is 0 for the whole analysis, so a narration that runs between stages runs with the cache off; its speed was not measured.
- **Known small inaccuracy:** if an analysis is waiting for a narration, a second narration waiting behind it says "Waiting for Analyze & Clone to finish".

## Not verified

- **Engine:** no 30- or 60-minute upload was run, so flat memory, timing and Cancel are unchecked at that length (Review Focus 1). The streamed overlap-add is unit-tested, and Cancel within one window is tested with a fake Kim.
- **Engine:** no real-model test of a noisy upload (pink noise at −5 dB) or two similar voices (Review Focus 2 and 3); only the two-voice `say` conversation over music.
- **Engine:** the extension past 15 s is checked by unit tests only. The engine's real run picked 11.8 s; the browser check's picked 16.4 s, but which rule took it there was not inspected.
- **Engine (second fix pass):** memory was not measured while a narration and an analysis took turns; the exclusion is tested with fakes and was seen working with real models (above), not profiled. A Transcribe file waiting on a stage was tested with fakes only.
- **Engine:** the real CAM++ download (GitHub release URL) was not exercised; it is tested with a fake fetch, and the model was copied from the spike folder (checksum matches).
- **Engine:** `uv add` also changed two unrelated lines in uv.lock (an nvidia-nvjitlink dependency entry and a tzdata marker): resolved in the second fix pass (this uv drops them).
- **Web page:** only a 36 s, 0.3 MB file. Not checked: a 30 or 60 minute upload (upload progress, the estimate, memory) or the page's 4 GB limit.
- **Web page:** the job errors `unreadable_audio`, `too_long`, `ffmpeg_missing`, `interrupted` and `internal` were not triggered in the browser; only `not_found`, `model_missing` and `cancelled` were seen.
- **Web page:** the path where the auto-pick can't find 10 s of clear speech for a speaker who has enough ("Add segments below") was not reached with real data. The second review reached it with real models, but only through the language bug (since fixed), so a genuine case is still unseen.
- **Web page:** Chromium only; Safari, the likely Mac browser, was not checked. The focus fallback relies on `offsetParent`, and the styling on `:has()`.
- **Web page:** no screen reader was run (accessibility tree, labels and focus rings only). Dark mode was not looked at; speaker-colour contrast was not measured.
- **Web page:** the "engine not responding" retry while polling was not tested.
- **Web page:** arrow keys across speakers start an auto-pick for each speaker passed; stale ones are skipped before they are sent, but the one in flight finishes. Not measured on a file with many speakers. Resolved in the second review: the one in flight is aborted.
- **Fix pass:** the page's `pick_changed` handling was not run in a browser at the time; it was in the second fix pass (above).
- **Fix pass:** the `emit.cancelled()` check relies on the server noticing a closed page during a long NDJSON call with no events. Narrate relies on this too; it was not checked with a real reload. Second review: a real reload during an auto-pick settled in 4.3 s, which suggests the server noticed the closed page; Narrate's case is still unchecked.
- **Fix pass:** no concurrency test of the `_picked` lock (two picks racing, or a pick finishing mid-save).
- **Fix pass:** not checked whether the diarizer can return overlapping turns for one speaker (merge_gap 0.5 suggests not). If it can, units from different regions could still overlap.

## Licence notes

- **Kim (separator) weights, unclear:** mlx-audio 0.6.13's `MelRoFormerConfig.kim_vocal_2` docstring tags the weights GPL-3.0 (author-tagged June 2025), while the MLX conversion repo's LICENSE file says MIT. The spike's measurement report records the tag going from unknown to GPL-3.0 (June 2025) to MIT (April 2026). "Use Kim for now" rests on MIT weights; if the GPL-3.0 tag is right, shipping these weights carries GPL obligations. Kim's training data is also non-commercial (MUSDB18, academic use only; MoisesDB, CC BY-NC-SA 4.0; about 1,400 undisclosed tracks). The manifest and Models page say "Unclear … Re-check before release." Re-check both before any public release.
- **Nemotron and CAM++ training data:** counsel questions, below.

### Open items for later milestones (from the measurement report)

- **−27 LUFS for recorded and imported voices:** the voice encoder's embedding depends on level (the same clip scores 0.934 against itself at −16 LUFS and 0.888 at −40 LUFS). Analyze & Clone references go in at −27 LUFS; Milestone 3's record and import paths do not. Normalising those too would make every voice condition the TTS alike, but changes how existing voices condition. Needs a decision. **Decided 2026-12-25:** new voices are levelled to −27 LUFS when they are imported, measured on the voice alone, and the voices already in the library keep their files. A side effect to know: narrations from loud imports come out about 9 to 12 dB quieter than before. See the polish pass below.
- **Dereverberation:** the room is most of the remaining similarity gap (0.074 of 0.093 cosine). No dereverberation model is approved, and DeepFilterNet3 makes reverberant speech worse. Approve evaluating one, or accept that clones carry the room.
- **The 8 GB clone step:** Analyze is projected to fit 8 GB with one model loaded at a time, but the clone step does not: the Milestone 3 MLX TTS needs 5.4 GB even with MLX's cache off. Accept swap and slow clones, or test a smaller TTS setting. No 8 GB Mac was available to measure.
- **Counsel questions (not blockers):** Nemotron's OpenMDW-1.1 makes the licensee responsible for clearing other people's rights, and its training data includes LDC Fisher, CALLHOME, AMI, VoxConverse, DIHARD III, AliMeeting and YODAS-v2. CAM++ is trained on VoxCeleb2, offered for research under CC BY 4.0.
- **TIGER-vs-Kim clone comparison never run:** the rule for making Kim the default asked for a clone-similarity gain over DBS-TIGER, but the spike cloned only from Kim stems. The evidence is indirect (Kim's stems score 20.7 dB against TIGER's 13.7, and its clones are within seed noise of a perfect separator). TIGER stems for the three vlogs are already in the spike's `results/sep-out/tiger/`; re-running `e2e_prep.py`, `e2e_clone.py` and `e2e_eval.py` on them gives 18 paired takes.

## Not built in M4 (from the plan)

- DBS-TIGER fallback: doesn't fit 8 GB and runs at 0.34–0.8× real time. Its 4 MPS fixes stay recorded in the spike's `vendor/vs_dbs/CHANGES.md` until the release licence check decides.
- DeepFilterNet3 and dereverberation: neutral to harmful after Kim in the spike.
- DNSMOS.
- Model Unload buttons and the CPU-render warning (the inspiration notes' M4 candidates): everything here is MLX on the GPU and freed after each stage, so neither has a case yet.

## Change (2026-12-24)

- **The permission box was removed from the save form, at the owner's request.** Save turns on once the chosen segments are ready and the voice has a name. `analyze.save` no longer takes `consent` or answers `consent_required`. The voice is still tagged `source: uploaded`, with no `consent` key in its `voice.json`.
- **Gone with it:** clearing the tick on every speaker change (fix 1 of the second fix pass), and Clone's consent check, which answered 409 `busy` while a stage ran.
- **What stays:** the "Only clone voices you own or have permission to use" note on the page and in the README, the "AI-generated by Voice Studio" tag on exported files, and the Perth watermark.
- **Voices saved from an analysis before keep their consent record** and still list, play, rename and move to the Trash.

## Polish pass (2026-12-25)

### −27 LUFS for recorded and imported voices: decided

- **Decision: new voices are levelled to −27 LUFS when they are imported; the voices already in the library keep their files.** `library.import_voice` levels every new reference, so Clone's recordings and Library imports now sit where Analyze & Clone's and Design's references already were; those two pass through it too, and come in at −27 already.
  - It runs after ffmpeg writes reference.wav and after the too_short check, so a refused clip is never read and every error keeps its order; the length, the 30 s cap and the errors are unchanged.
  - The gain is `analyze.py`'s own levelling (clipped to ±1, written as 16-bit PCM), set from the level of what the speech detector (`stt._speech`) hears, not of the whole clip. The clip's loudest 32 ms is put at 0 dBFS first, so a quiet voice clears the detector's fixed −45 dBFS floor; frames it doesn't hear count as silence, so pauses weigh as they would in a whole-clip measure; and the clip's mean is taken out first, since a DC offset would make a step at each cut. When too little is heard to measure (a tone, music), the whole clip is measured.
  - A clip at or below −90 LUFS isn't rewritten, so silence stays bit for bit. BS.1770's −70 LUFS gate makes anything quieter read −99, so in practice the line sits near −70: a −68 LUFS clip was levelled (to −27.57) and a −75 one left alone (the review, on the first version).
- **Why:**
  - The voice encoder's embedding depends on level (the open item above: one clip scores 0.934 against itself at −16 LUFS and 0.888 at −40).
  - Neither TTS backend levels a reference: the MLX Chatterbox (`mlx_audio`'s `chatterbox`) and the torch `ChatterboxMultilingualTTS` read it as it is. In the installed packages only the Turbo models, which Voice Studio doesn't load, have such a step (chatterbox's, to −27 LUFS).
  - So a clone takes its reference's level: from −40 LUFS references the takes came out at −39.2 to −42.1 LUFS, and from the same references levelled to −27, at −25.9 to −28.5.
  - Existing voices' files are left as they are: they sound and clone as they did, and only new imports change.
- **Measured, with real models and the default MLX backend.** Two macOS voices, Samantha (12.31 s, −16.2 LUFS) and Daniel (12.88 s, −18.58 LUFS), at 24 kHz mono, shorter than the 15 s planned. Each was brought down to −40.0 LUFS, then imported (−27.0 out, the same length). Each voice read 2 sentences 3 times from each reference, 24 takes, with the same seed on both takes of a pair, each scored by CAM++ cosine against the clean original. Mean (range):
  - Samantha: quiet 0.7443 (0.7110–0.7664), levelled 0.7678 (0.7398–0.7909).
  - Daniel: quiet 0.7227 (0.6813–0.8034), levelled 0.7693 (0.7207–0.8233).
  - Levelled minus quiet, paired: +0.035 on average, 9 of 12 pairs higher, −0.083 to +0.139, paired t 1.97 (df 11, two-sided p between 0.05 and 0.10). Better on average; not proven at n = 12. A different voice scores 0.090 (−0.039 to 0.210).
  - The scorer hardly hears level: the references score 0.9979 and 0.9980 quiet and 0.9983 and 0.9987 levelled against the clean original, and rescoring every take after levelling it to −27 moved the scores by 0.0019 on average and left the gap at +0.0350 (9 of 12, t 1.93).
  - From loud references (the fix step: the clean −16.2 and −18.6 LUFS imports against their −27 versions, the same seeds): +0.007 on average, −0.083 to +0.084, 7 of 12 higher. Levelling a loud reference neither helps nor hurts the clone.
  - 139.4 s for the 24 takes (about 5 s a take); 130 s for the loud-reference run.
- **Fix (low, found by the review): a cough set the level.** The first version measured the whole clip, and BS.1770's relative gate let one short loud sound set the gain, so the voice came out quieter than it went in. On 15–16 s `say` clips: −25 LUFS speech with a 0.5 s noise burst at −10 LUFS landed at −30.4; −40 LUFS speech with the same burst at −55.1; 2 s of speech at −15 inside speech at −45 at −56.3; a 2 ms click at 0.99 inside −45 LUFS speech at −32.9. Measuring what the detector hears puts every burst case at −26.9 to −27.0, and clean speech stays at −27.0. The review's suggestion, levelling the whole clip before gating as `design._cut` does, heard 0.0 s of speech in the −40 + burst case and still gave −55. The review's 21 edge inputs stay within 0.6 dB of the first version: hard-clipped speech −26.41, a 25 Hz rumble −26.44, the rest −26.88 to −27.45. Left as they were: a 2 ms full-scale click inside a word still leaves the clip 6 dB short (−33.0), since it shares a speech frame, and loud speech inside quiet speech still sets the level from the loud part (−56), as BS.1770 does by design; the other way would clip the loud part. The step takes about 0.09 s for a 30 s import once the libraries are loaded.
- **Fix (found in the final check): a clip that ends one sample short of a detector frame failed to import.** The detector's 32 ms frames, counted back at 24 kHz, are 768 samples each, so for a clip of 768n − 1 samples (about 1 clip in 768 under 30 s; a 30 s clip is never one) the voice mask ran one sample past the audio, and the import stopped with an unexpected error. The mask is now cut to the clip. `test_import_levels_a_clip_that_ends_mid_frame[287999]` failed first with "operands could not be broadcast together with shapes (287999,) (288000,)"; `[288001]` passed before and after.
- **Tests:**
  - `test_import_levels_the_reference_to_minus_27_lufs_and_keeps_its_length[quiet]` and `[loud]`: −40 and −12 LUFS in, −27 ± 0.5 out, all 288,000 frames (12.0 s) kept. At HEAD they came out at −40.0 and −12.0.
  - `test_the_voice_is_levelled_whatever_comes_with_it[nothing]`, `[a cough]` and `[a DC offset]`: `[a cough]` read −54.97 on the first version, and with the mean left in, `[a DC offset]` alone fails.
  - `test_silence_imports_unchanged[digital silence]` and `[an idle microphone]`: 12 s of ±1 LSB noise (−92 dBFS) must come out sample for sample. The review found that the first silence test, zeros only, couldn't fail, since zeros stay zeros at any gain; with the −90 guard removed, the idle microphone comes out as −20 dBFS noise and its case fails.
- **Ruling: Narrate gets no output level of its own here.** A narration takes its voice's level: `narrate._save` writes takes unscaled, and neither the export nor `tts.synthesize` levels them. From the clean imports as they were (−16.2 and −18.6 LUFS) the takes came out at −14.4 to −14.9 LUFS (Samantha) and −18.6 to −19.4 (Daniel); from their −27 versions, at −26.0 to −26.6 and −27.6 to −28.2. By the means, a loud clean import now narrates 11.5 dB (Samantha) and 8.8 dB (Daniel) quieter than before, and a quiet one louder. The levelling stays: it helps quiet clones and costs loud ones nothing measurable, and it puts imports at the level designed and Analyze & Clone voices already have, whose narrations likely sit near −26 to −28 LUFS too (not measured). An output level for Narrate is the owner's call; it would go in `narrate._save` or the export. The Voice Changer and Dub level their own output. — Cost if wrong: narrations from loud imports come out 9 to 12 dB quieter than before, at about −26 to −28 LUFS, below the −16 to −19 LUFS common for spoken word. Nothing is lost, and an output-level step would undo it.
- **Ruling: no migration.** — Cost if wrong: voices imported before 2026-12-25 at different levels still clone at different levels; importing the clip again levels it.
- **Not checked:**
  - The torch backend (the languages Chatterbox Multilingual speaks) and references in other languages: only English through the MLX backend was measured, from references of 12.3–12.9 s.
  - A real quiet recording with noise: levelling it to −27 raises its noise floor too, by up to about 13 dB.
  - Clone's recording and Library import end to end, through a live engine or the page with a real microphone: these ran in the fast server and clone tests and as direct `import_voice` calls.
  - The Voice Changer levels a reference again, over the whole clip, when it uses it (`changer.py`), so a cough kept in a reference likely still sets its prompt level there.
- **Test runs:** real models, one process at a time, on the final engine: `test_analyze.py -m model` 4 passed (175 s), `test_design.py` 2 (85 s), `test_narrate.py` 1 (83 s) and `test_changer.py` 9 (126 s), with `test_stt.py` 16 (32 s) and `test_server.py` 1; Narrate's test and the Voice Changer's cloned-voice case import through `import_voice`. The whole fast suite on the final tree: 871 passed, 45 skipped.
- Data: `~/.voicestudio-spike/checks-2026-12-25/voices/` (`measure.py`, `measure.json`, `rescore.json`, `takes/`), `review-engine/v1/`, `fix-engine/v1/` and `fix-engine/narration/`.
