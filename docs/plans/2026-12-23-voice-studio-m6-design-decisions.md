# Voice Studio — Milestone 6 decisions (Design a voice)

Plan: `2026-12-23-voice-studio-m6-design.md`. Built under the user's "do less checks and implement the project first, check will be later" (2026-12-23): fast tests only. **The real-model checks below are deferred, not done.** Both models (Qwen3-TTS VoiceDesign 8-bit, VoxCPM2 8-bit) are downloaded and marked installed; neither has been run by this code.

Verified at commit time: default suite 807 passed, 46 skipped (`uv run pytest -q`); `node --check app.js` OK; the page's calls compared field by field with the engine's RPCs and route (params and their lower-case values, the 23 language codes, status values, candidate shape, waiting, every error code, the candidate URL, the save return value).

## What was built

- `models.py`: `qwen3-tts-voicedesign-8bit` and `voxcpm2-8bit`, feature `design`, licence `apache-2.0`, pinned revisions and file lists from the plan.
- `tts.py`: backend kinds `qwen-design` and `voxcpm` behind the same one-model-in-memory switch as Chatterbox, loaded offline from the models folder; `DESIGN_MAX_S = 60` caps one take; "Waiting for Design to finish" / "another design".
- `design.py`: `ROUTING` (Qwen for zh en ja ko de fr ru pt es it, VoxCPM2 for the other 13), one neutral passage per language, `describe()` (text + choices → instruction), the job (cancellable wait for the model, 3 seeded candidates, 24 kHz, −27 LUFS, the 10–30 s rule, each file written whole), RPCs `design.create/get/cancel/delete/save`, 7-day trash at start-up; `tests/test_design.py` (fast tests plus 2 real-model tests written, not run).
- `server.py`: `GET /api/design/{id}/candidate/{n}.wav`.
- Page: `#/design` and `#/design/<id>` (description with a live 500 count, three example chips, gender/age/pitch/pace radio chips with Any, language select, three fixed-height candidate rows that fill in one by one, Cancel → Generate again, Change the description, Use this voice → name + languages → Save, missing-model notices).
- Library cards name every language (`Intl.DisplayNames` behind the page's own list), so a designed Dutch voice reads "Dutch", not "nl".

## Rulings (where the plan was silent or wrong — cost if wrong)

Engine:
1. A choice outside its list → `bad_params`; "Any" is a missing key, null, "", "any" or "Any", stored as null — none.
2. Instruction = trimmed text (+ "." if it doesn't end a sentence) + "A [female|male ]voice[, young|adult|older][, low-|medium-|high-pitched][, speaking slowly|at a normal pace|quickly]." — the models may follow the choices less well; a one-function edit (`describe`).
3. `job.json` and `design.get` also carry description, gender, age, pitch and pace (now in the plan's contract), so Generate again re-sends exactly what made a design, even from another tab — none.
4. A take under 10 s is generated once more reading the passage twice, with the same seed; if still under 10 s it is kept and `design.save` refuses it with `too_short` (the page has its own message for that) — the user meets it at Save, not during generation.
5. Over 30 s: cut in the middle of the last pause of ≥ 0.2 s between 10 and 30 s (the speech gate on a 16 kHz copy levelled to −23 LUFS); no pause → cut at 30 s with a 10 ms fade — a cut could land mid-word only with no pause in 20 s.
6. One take is capped at 60 s (Qwen 750 tokens at 12.5/s; VoxCPM2 375 at 6.25/s) — otherwise a take that never stops runs to 655 s / 320 s.
7. VoxCPM2 reads "(description)text": brackets in the description become spaces before it is sent; the saved record keeps the original — those descriptions lose their bracket punctuation.
8. Seeds: base = the job id's first 8 hex digits, candidates base+1..3; not stored (recomputable) — every new job gives new voices.
9. Qwen gets the language's English name (`tts.LANGUAGES`); a test checks all 10 against the installed config's codec language ids — none.
10. The Hindi, Polish and Russian passages avoid first-person past tense (it marks the speaker's gender) — slightly less personal text.
11. Cancel stops after the candidate in progress (that one is still written); a written candidate can be saved from a running, cancelled or interrupted design — none.
12. `design.save`: null or [] languages → the generated language; codes must be among the 23; duplicates dropped; the consent record is `{"kind":"designed","description":<instruction>,"model","date"}` — none.
13. The design model stays loaded after a job, as Chatterbox does after Narrate — 3–4 GB held while idle until another feature runs.
14. The cancellable lock wait is a copy in `design.py`, as in `changer.py` and `analyze.py` — small duplication to fold later.
15. No `design.list` (the contract has none) — a past design is reached by its URL or by coming back from another tool.

Page:
16. The Changer's layout: the form hides while a design shows; "Change the description" brings it back with its values — one extra click to tweak (DESIGN.md: one primary button per screen).
17. After Save the page stays put: toast + an inline "Saved … to the Voice Library" line whose "Open Voice Library" link takes focus — a link in a 6 s live-region toast isn't reliably reachable by keyboard; staying lets you save a second voice.
18. Choice groups use the existing radio-chip switch (native radios: arrow keys and group labels) — looks only.
19. No copy of `ROUTING` on the page: an up-front notice only when both models are missing; with one missing, `model_missing` names it ("Dutch needs Voice designer (VoxCPM2)") — with one model installed you learn at Generate, not before.
20. The count is trimmed code points, matching the engine; the trimmed text is sent — trailing spaces don't count.
21. The suggested name is the instruction's first three words (≤ 40 chars), replaced only while unedited — an awkward suggestion you retype.
22. Example chips replace typed text only after a confirm — one extra dialog.
23. Left out (not in the plan): time estimate, recent-designs list, Move to Trash (`design.delete` unused by the page).
24. The save form lists all 23 languages with the generated one ticked — a taller form.
25. When a run ends, focus moves to the panel heading if Cancel had it; the end sentence is in the status line, with no toast — no toast at the end of a run.

## Deferred checks (run in the check batch)

1. Real-model tests: `cd engine && VS_TEST_MODELS_DIR="$HOME/Library/Application Support/VoiceStudio/models" uv run pytest -q -m model tests/test_design.py` — an en job (Qwen) and an nl job (VoxCPM2) each give 3 finite 10–30 s candidates at 24 kHz near −27 LUFS, and a saved candidate narrates. Watch the engine log for "Could not load tokenizer" / "Could not load speech tokenizer" (Qwen's loader swallows them; they would surface later as `internal`).
2. One job in each of the 23 languages, recording candidate lengths: passages should land at 12–20 s and rarely hit the read-twice or cut rules; `DESIGN_MAX_S` should never cut a normal take, including "speaking slowly" on the doubled passage.
3. Each passage reads naturally and comes out in the right language (native speakers or a Whisper round trip); watch VoxCPM2 on ms (vs Indonesian) and no (vs Danish).
4. Seeding: same seed + description + text → the same voice; the 3 seeds → audibly different voices, for both models.
5. Listening across descriptions and choices; Qwen vs VoxCPM2 on the 10 shared languages (a switch is one line in `ROUTING`).
6. Time and peak memory per generation for each model on the 16 GB Mac, cache limit 0 as the job runs it.
7. A designed voice keeps its character when Chatterbox narrates other languages, and through the Voice Changer (the spec's "Beta" rule).
8. Browser walkthrough of `#/design`: nav and title; the 500 count and limit alert; Generate disabled with nothing chosen; example chips; keyboard-only path and focus rings; status line Starting → waiting → "Generating voice n of 3"; rows fill with no layout shift; playback pauses other players; Cancel mid-run; reload at `#/design/<id>` mid-run and done; another tab refills the form from `design.get`; Save → toast → Library card with the Designed badge and full language names; missing-model notices (rename a `.complete`); engine stopped mid-run; `#/design/not-a-uuid`; 390 px width; dark mode.
9. While a design runs, Narrate, the Voice Changer and Analyze & Clone say "Waiting for Design to finish"; a second design says "another design".
10. The `too_short` save path (needs a take that stays short after the doubled passage).
11. VoiceOver: radio groups announced by their legends, "Play voice 1", "Use this voice, voice 1", the status line once per change, notices and errors announced.

## Check batch results (2026-12-24)

- **Waiting (check 9), from the live locking run (M5 check 4).** A design started behind a conversion said "Waiting for the Voice Changer to finish", started by itself, and gave 3 candidates. An analysis waiting behind that design said "Waiting for Design to finish". The texts were stale or wrong in places, and both are fixed (see the M5 results): `tts.turn` names the holder before the job goes on, and every waiter updates its text when the model passes to another job. A design is one of the jobs on `tts.turn`. Design's Qwen beside a Whisper left loaded by a transcription peaked at 8.63 GB physical footprint.
