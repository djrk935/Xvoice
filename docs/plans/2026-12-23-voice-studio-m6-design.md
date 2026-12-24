# Voice Studio — Milestone 6: Design a voice (localhost)

User decisions: "go on autopilot from now on" (2026-12-23); "do less checks and implement the project first, check will be later" (2026-12-23), so M6 is built with fast tests only and its real-model checks join the deferred batch; "you got my ok for this" (2026-12-23) for the M6 model download and the licence call between Qwen3-TTS VoiceDesign and Parler-TTS; "Yes, add VoxCPM2" (2026-12-23) for the third model the research found. Every other design call is the orchestrator's.

**Goal:** describe a voice in words ("warm, older woman, calm, British") and/or set gender, age, pitch and pace; the app generates 3 candidates reading the same lines; play them, generate again if none fits, name the one you like and save it. It joins the Voice Library as "Designed" and works everywhere a cloned voice does (Narrate, Voice Changer, later Dub), because the chosen clip becomes its `reference.wav` for Chatterbox.

**Spec:** `docs/specs/2026-12-22-voice-studio-design.md` §2 (Design row), §3 ("Voice Design trick": the generated clip becomes the reference sample for Chatterbox). Spec deviation: Qwen3-TTS VoiceDesign and VoxCPM2 replace Parler-TTS (below).

## Model choice (research run, 2026-12-23; facts in `~/.voicestudio-spike/m6spike/research.json`)

| | Qwen3-TTS 1.7B VoiceDesign (MLX 8-bit) | Parler-TTS (mini v1.1 / multilingual v1.1 / large v1) | VoxCPM2 (MLX 8-bit) |
|---|---|---|---|
| Licence | Apache-2.0 weights and code, confirmed by a separate check of the card, the GitHub LICENSE and every mlx-community conversion | Apache-2.0 | Apache-2.0 weights and code: the openbmb and mlx-community cards (not gated; "free for commercial use") and the OpenBMB/VoxCPM GitHub LICENSE, checked by the orchestrator |
| Runs on the installed engine | Yes: mlx-audio 0.6.13 `qwen3_tts`, `generate_voice_design(text, instruct, language)` | No: `parler_tts` pins transformers 4.46.1 (installed: 5.27.1) and needs descript-audio-codec from git; no MLX port in 0.6.13 | Yes: mlx-audio `voxcpm2` |
| Languages | 10: zh en ja ko de fr ru pt es it | 1 (mini, large) or 8 (multilingual) | 30 |
| Size, speed | 3.08 GB; ~1.7× real time (mlx-audio's benchmark, 6-bit); 3.9 GB peak | 3.75 GB fp32 (large 9.3 GB) | 3.23 GB; ~0.85× real time |
| Instruction-following (InstructTTSEval, vendor-reported, EN APS/DSD/RP) | 82.9 / 82.4 / 68.4 | 63.4 / 48.7 / 28.6 | 84.2 / 83.2 / 71.4 |

**Decision: both, chosen by the voice's language.**
- `qwen3-tts-voicedesign-8bit`: `mlx-community/Qwen3-TTS-12Hz-1.7B-VoiceDesign-8bit` rev `f90d617701d9f7f4ca499291e0b57f2b3c2fd2ee`, allow-patterns `config.json`, `generation_config.json`, `model.safetensors`, `vocab.json`, `merges.txt`, `tokenizer_config.json`, `speech_tokenizer/config.json`, `speech_tokenizer/model.safetensors` (3,080,066,057 B), feature `design`, licence `apache-2.0`. Used for its 10 languages (zh en ja ko de fr ru pt es it): twice VoxCPM2's speed, 24 kHz like Chatterbox, best Chinese scores.
- `voxcpm2-8bit`: `mlx-community/VoxCPM2-8bit` rev `d52725898a0675703f7f9ddc5a4d1a3cdbb99032`, allow-patterns `config.json`, `model.safetensors`, `tokenizer.json`, `tokenizer_config.json`, `special_tokens_map.json` (3,225,461,623 B), feature `design`, licence `apache-2.0`. Used for the other 13 Chatterbox languages (ar da el fi he hi ms nl no pl sv sw tr). Called as `generate(text, instruct, inference_timesteps=10, cfg_value=2.0)`; it detects the language from the text; 48 kHz output, resampled to 24 kHz.
- So the language picker offers all 23 Chatterbox languages (`tts.LANGUAGES`). Both models are installed together from Models ("Design"); a job needs only the one its language routes to. Which model is better on the 10 shared languages is a listening question for the deferred checks; the routing table is one dict (`design.ROUTING`), so switching is a one-line change.
- Parler is out (dependency conflict, weaker instruction-following).

## Decisions

- **Engine module `voicestudio_engine/design.py`.** Each design model is a TTS backend kind in `tts` (`"qwen-design"` and `"voxcpm"` beside `"mlx"` and `"torch"`), so it loads through `tts._backend(kind)` under `tts._lock`: one TTS model in memory at a time, Narrate, the Voice Changer and Analyze & Clone stages wait for it (and it for them) with named messages ("Waiting for Design to finish"), and `analyze._alone` unloads it like the others. Loaded offline with mlx-audio's `load_model(models_dir()/<manifest id>)`.
- **Jobs survive a reload** through `jobs.py` (as Analyze and the Voice Changer): `VS_RENDERS_DIR/designs/<uuid>/` holds `job.json` and `candidate-1.wav` … `candidate-3.wav`; 7-day trash at server start. A generation is ~30 s, so candidates are written and shown as each finishes.
- **The description:** free text (≤ 500 characters, trimmed) plus four optional choices, each with "Any": gender (female / male), age (young / adult / older), pitch (low / medium / high), pace (slow / normal / fast). The choices become words appended to the text ("A female voice, older, low-pitched, speaking slowly."); text alone, choices alone, or both. Neither → `description_required`. The instruction is sent as the user wrote it (both models take descriptions in English or Chinese at least; the UI copy is English).
- **The lines it reads:** one fixed passage per supported language (a neutral 2–3 sentence paragraph of ~40 English words, so a clip lands at 12–20 s), in the voice's language picked on the page (the 23 Chatterbox languages; default English). Library references must be 10–30 s (`library.import_voice`): a candidate under 10 s is generated again once with the passage doubled; over 30 s it is cut at the last pause before 30 s (`stt._speech`).
- **Three candidates:** seeds `base + 1..3` (`mx.random.seed`), `base` from the job (a new job per "Generate again", so new voices each time). Each candidate is levelled to −27 LUFS (as Analyze & Clone stores its picks), 24 kHz 16-bit, written through `.tmp` + `os.replace`. `mx.set_cache_limit(0)` for the job, restored after. Cancel is checked between candidates.
- **Save:** `library.import_voice(candidate, name, languages, consent=record, source="designed")` with `record = {"kind": "designed", "description": <the full instruction>, "model": <manifest id used>, "date": <now>}`: a designed voice is nobody's, so the record says how it was made instead of who agreed. The languages field defaults to the language it was generated in; the user may add any Chatterbox language (Chatterbox reads other languages from the same reference).
- **No watermark on candidates or references** (they are never exported; every exported file is still marked by Narrate/Voice Changer).
- **Not built in M6 (ledger them):** generating candidates from both models in one job; a per-candidate "more like this" (seed variation around one candidate); the Voice Changer "Beta" decision (it needs designed voices measured through the changer: a deferred check); preview text the user types; batch-generating more than 3.

## API contract

- RPC `design.create {"description","gender"?,"age"?,"pitch"?,"pace"?,"language"}` → `{"id"}`; the job starts. Errors: `description_required`, `description_too_long`, `bad_language`, `model_missing` (names the model the language needs).
- RPC `design.get {"id"}` → `{"id","created_at","status":"queued"|"running"|"done"|"error"|"cancelled","progress":0..1,"waiting":str|null,"error"?,"description","gender","age","pitch","pace","instruction","language","model","candidates":[{"n":1..3,"duration_s"}]}` (a candidate appears when its file is written; the description trimmed and each choice null for "Any", so "Generate again" re-sends exactly what made it).
- RPC `design.cancel`, `design.delete` (to trash).
- `GET /api/design/{id}/candidate/{n}.wav` (n = 1..3; 404 until written). UUID and n validation.
- RPC `design.save {"id","n","name","languages"}` → the new voice (as `library.list` returns it). Errors: `not_found`, `bad_language`, plus `import_voice`'s.

## Web page

- Sidebar: Design loses "Soon". `#/design` (and `#/design/<id>` to resume after a reload).
- Form: description textarea with three example chips that fill it; the four choices as labelled segmented controls with "Any" selected; language select (the 23); "Generate 3 voices".
- Running: progress, waiting message, Cancel; candidate cards appear as each finishes, each with ▶ and "Use this voice".
- "Use this voice" → name (preset from the description's first words), languages (preset to the generated language; others addable), Save → toast, link to the Library, where the voice shows the existing "Designed" badge. "Generate again" starts a new job with the same inputs.
- Note under the form: "Designed voices are synthetic: they aren't anyone's real voice." `model_missing` → names the model and links to Models.

## Tasks

1. `tts` backend kinds `"qwen-design"` and `"voxcpm"` + two manifest entries + `design.py` + routes + waiting labels, with fast tests (description composition, validation, seeds, length rule with the model stubbed, job lifecycle, save record, routes). Real-model tests written (marker `model`), not run.
2. The page, against the contract.
3. Wire the two together (field-by-field), default suite and `node --check`.

## Deferred checks (run in the batch)

Real-model tests; listening to candidates across descriptions and languages, and Qwen against VoxCPM2 on the 10 shared languages; whether a designed voice keeps its character through Chatterbox in other languages; designed voices through the Voice Changer (the spec's "Beta" rule); memory and time per generation; the page in a browser.
