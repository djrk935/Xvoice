# Voice Studio — Milestone 3: Narrate + Clone (record) (localhost)

User decision 2026-12-22: "keep going on autopilot through Milestone 3 and the remaining of the project." Design calls are the orchestrator's, backed by the measurements below.

**Goal:** (1) **Narrate**: paste text, pick a voice and language, generate paragraph by paragraph (play each as it finishes, re-generate any one), export WAV/MP3/M4A labelled AI-generated. (2) **Clone (record)**: read a random consent sentence aloud (verified by Whisper), then record 10–30 s of speech → voice saved to the Voice Library with a spoken-consent record.

**Spec:** `docs/specs/2026-12-22-voice-studio-design.md`; builds on the M1 localhost and M2 plans (Guard, upload helper, NDJSON streaming, `stt.transcribe`, design system all reused).

## Engine measurements (orchestrator, 2026-12-22, Apple M1 Pro, 16 GB)

Round-trip test = generate with a cloned voice, transcribe the result with Whisper, compare.

| Engine | Speed (time ÷ audio length) | en / es | sw |
|---|---|---|---|
| `mlx-audio` 0.6.13 + `mlx-community/chatterbox-multilingual-v3` (MIT, rev `03565773edd72e949572557597af8063bb49a18a`, 2.7 GB) + `mlx-community/S3TokenizerV2` | ~1.5–2× (while other GPU work ran) | word-perfect | **fails** (heard as Italian/Latin) |
| `chatterbox-tts` 0.1.7 (PyTorch) + `ResembleAI/chatterbox` v2 multilingual files (already in the manifest, already downloaded) — CPU | ~7.6× | word-perfect | near-perfect |
| same — MPS | ~15× | — | — |

Notes from the scouting:
- `chatterbox-tts`'s Perth watermarker needs `pkg_resources` → pin `setuptools<81`.
- PyTorch path loads `Cangjie5_TC.json` through the Hub (fails offline; harmless except for Chinese) and pkuseg downloads `spacy_ontonotes.zip` from GitHub into `~/.pkuseg` on first load — **a network call at runtime; must be eliminated** (download it as part of the model install into the models dir and point pkuseg there, or load the Chinese segmenter only when `zh` is used and from the local copy).
- `mlx-audio`'s `Model.from_pretrained(ckpt_dir, s3_tokenizer_repo=...)` calls `snapshot_download` for the S3 tokenizer → must load from our local models dir with no network.
- A quick MLX conversion of the v2 weights produced silence (mis-mapped); not pursued.
- `mlx-community/S3TokenizerV2`: pin rev `e0c9886f0e1c35ae85b1f27277416fb19fc72bec`; files `config.json` + `model.safetensors` (494,868,984 bytes). Its model card states **no licence**; base model `FunAudioLLM/CosyVoice2-0.5B` (Apache-2.0) → manifest licence `"apache-2.0 (upstream FunAudioLLM/CosyVoice2-0.5B; model card silent)"`, and list it under the spec's release-blocking licence checks.
- **Dependency clash:** `chatterbox-tts` 0.1.7 pins `transformers==5.2.0`, `safetensors==0.5.3` and pulls `gradio==6.8.0` (demo UI, unused); `mlx-audio` 0.6.13 needs `transformers>=5.14`. Measured working set (both backends in one venv): torch 2.6.0, torchaudio 2.6.0, transformers 5.27.1, safetensors 0.8.0, numpy 1.26.4, mlx 0.33.0, huggingface-hub 2.8.0. In `engine/pyproject.toml` use `[tool.uv] override-dependencies` to lift the transformers/safetensors pins and drop gradio with an impossible marker (`"gradio; sys_platform == 'never'"`); the real-model tests prove the torch path still loads.

## Decisions

- **Two TTS backends behind one interface** in `voicestudio_engine/tts.py`:
  - `mlx` (default): chatterbox-multilingual-v3 via mlx-audio, `exaggeration=0.5`, **`repetition_penalty=1.2`** (sweep: mean round-trip error 0.19 at 1.2 vs 0.36 at 2.0, which wrecks es 0.79 / nl 0.92 / it 0.50), other defaults.
  - `torch` (fallback): chatterbox-tts v2 multilingual on **CPU** (faster than MPS here).
  - `ROUTING: dict[str, str]` — language → backend, **decided by a measured sweep**: for every one of the 23 Chatterbox languages, 2 sentences, cloned from the English fixture voice, Whisper round-trip word error rate. Orchestrator ruling (made before any torch result existed): word error after forcing Whisper's language can hide a wrong accent, so a language is *suspect* when its MLX error is > 0.35 **or** Whisper's auto-detection missed it on a sentence; suspects also run on `torch`, which takes the language only if it wins clearly (error lower by > 0.10, or no worse with more sentences recognised as the right language), because MLX is ~5× faster. The sweep script is committed (`engine/scripts/tts_language_sweep.py`), its result table is committed as `docs/tts-language-quality.md` (+ `.json` with every transcript), and `ROUTING` must equal the table's final block. **Result:** `torch` for `da, el, fi, ja, ms, no, sv, sw`; `mlx` for the other 15. Hebrew stays on `mlx` with limited quality (0.59 MLX vs 0.49 torch — no clear win).
  - Only one TTS backend in memory at a time (16 GB machines); switching unloads the other. Whisper stays independent.
- **Manifest:** add `chatterbox-mlx-v3` (feature `tts`, the MLX repo at the pinned revision) and `s3tokenizer-v2` (feature `tts`, required by MLX; pin its current revision; record licence) — keep `chatterbox-multilingual` (relabel in the UI as "Chatterbox (high quality, slower)", feature `tts-hq`). Narrate/Clone need the MLX pair; languages routed to `torch` additionally need `chatterbox-multilingual` (UI says so). Add pkuseg's `spacy_ontonotes` asset as part of whichever model needs it if the builder keeps Chinese on a path that uses pkuseg.
- **Offline proof:** a real-model test runs generation in a subprocess with `HF_HUB_OFFLINE=1`, `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY=http://127.0.0.1:9`, and `HOME` pointed at a fresh tmp dir (so no `~/.pkuseg` or HF cache can be reused) — for `en`, `sw` and `zh`. It must succeed.
- **Watermark + label:** every exported file gets metadata comment `AI-generated by Voice Studio` (ffmpeg `-metadata comment=...`). Apply the Perth implicit watermark to every generated clip (both backends) if it costs < 15% of generation time; otherwise metadata only — ledger which.
- **Stock voice:** one built-in voice, "Studio Default", so Narrate works with an empty library. The MLX repo ships no default conditionals (no `conds.safetensors`), so (orchestrator ruling, replaces the models-dir idea): generate a ~10 s reference clip **once, at build time,** with the torch backend's built-in default voice (`conds.pt`, MIT) and commit it as `engine/voicestudio_engine/assets/studio-default.wav` (24 kHz mono s16, < 1 MB) with a `README.md` beside it recording the text and command. Then Studio Default never needs the 3.2 GB torch model. Never shown in the Voice Library (not a person's voice; no consent record).
- **Offline loading (orchestrator rulings from reading mlx-audio 0.6.13):**
  - `Model.from_pretrained(ckpt_dir, s3_tokenizer_repo=...)` always calls `huggingface_hub.snapshot_download(repo_id=s3_tokenizer_repo)` (chatterbox.py ~L547; imported inside the function) — no local-path option. Wrap the call in a scoped patch of `huggingface_hub.snapshot_download` that returns `<VS_MODELS_DIR>/s3tokenizer-v2` for `mlx-community/S3TokenizerV2` and **raises** for any other repo, so no network is possible. Pass `ckpt_dir` as the local folder (it exists, so no download).
  - Cangjie (Chinese): the MLX tokenizer reads `Cangjie5_TC.json` from the model folder first (tokenizer.py ~L174) and only falls back to `hf_hub_download` → keep `Cangjie5_TC.json` in the MLX manifest entry's `allow_patterns`; the torch path's Hub fetch must also be redirected to the local copy.
  - pkuseg: **both** paths call `spacy_pkuseg.pkuseg()` (MLX tokenizer.py ~L199–206), which downloads `spacy_ontonotes` into `~/.pkuseg` on first use. Give it a local model directory instead (builder's choice of mechanism; record the source URL, pinned version and sha256 if you add a non-Hugging-Face download), or, if that proves impossible, skip segmentation and measure the Chinese round-trip error with and without it — ledger the choice.
- **Text handling:** max 20,000 characters per narration; split on blank lines into paragraphs; paragraphs over 300 characters split at sentence ends (`.!?。！？` and newline), never mid-word; empty paragraphs dropped.

## API contract

### `voicestudio_engine/tts.py`
- `LANGUAGES: dict[str, str]` — the 23 codes → English names.
- `ROUTING: dict[str, Literal["mlx","torch"]]`.
- `required_models(language) -> list[str]` — model ids that must be installed.
- `synthesize(text: str, language: str, reference_wav: Path | None, expressiveness: float = 0.5, cancelled=None) -> np.ndarray` (float32 mono, 24 kHz). Errors: `RpcError` `bad_language`, `model_missing` (message names the model to download), `text_too_long` (one chunk > 300 chars after splitting — internal guard), `cancelled`.
- `split_text(text: str) -> list[str]` (pure; rules above).
- Holds its own lock (one synthesis at a time), separate from the STT lock.
- RPC `tts.languages {}` → `[{"code","name","backend","models":[ids],"installed":bool,"seconds_per_char":float,"quality":"good"|"limited"}]` (orchestrator addition: feeds the Narrate language picker, its "slower, higher quality" hint, the `model_missing` link and the time estimate). `quality` is `"limited"` where the routed backend's sweep error is above 0.35 (today: Hebrew, weak on both backends) — a `QUALITY_LIMITED` set in `tts.py` copied from the table; the picker shows "limited quality" next to those languages. `seconds_per_char` per backend is a constant in `tts.py`, measured on this machine and recorded with how it was measured.

### Narrations (`voicestudio_engine/narrate.py`)
Rendered audio lives in `VS_RENDERS_DIR` (default `~/Library/Application Support/VoiceStudio/renders`), one folder per narration `<uuid>/` with `narration.json` (`{id, created_at, voice_id, language, expressiveness, paragraphs:[{text, status: "pending"|"done"|"error", duration_s}]}`) and `p<index>.wav`. At server start, narration folders older than 7 days are moved to the trash dir.
- RPC `narrate.create {"text","voice_id"|null,"language","expressiveness"}` → streams progress events with `message` = `"paragraph <i>/<n>"` **plus** a progress event `{"event":"paragraph","index":i,"duration_s":...}` as each paragraph finishes, then `{"result": narration}`. Validation: `empty_text`, `text_too_long` (> 20,000 chars), `bad_language`, unknown `voice_id` → `not_found`, `model_missing`.
- RPC `narrate.regenerate {"id","index","text"?}` → re-renders one paragraph (optionally with edited text) → updated narration.
- RPC `narrate.get {"id"}`, `narrate.delete {"id"}` (to trash).
- `GET /api/narrations/{id}/p/{index}.wav` → audio/wav (UUID + int validation; 404 otherwise).
- `GET /api/narrations/{id}/export?format=wav|mp3|m4a` → joined paragraphs with 0.4 s silence between, metadata comment set, `Content-Disposition: attachment; filename="narration-<first words>.<ext>"`. 409 `not_ready` if any paragraph isn't done.
- Disconnect during `narrate.create` → stop after the current paragraph; finished paragraphs stay (the page can resume with regenerate).
- **Note on `/api/rpc` event shape:** extend the NDJSON stream to pass through any `{"event": ...}` object a handler emits (today only `progress`); keep `progress` unchanged.

### Clone (record)
- RPC `clone.consent_phrase {"name"}` → `{"phrase": str, "token": str}` — phrase like `"I, <name>, agree to let Voice Studio clone my voice. My code is <word> <word> <two-digit number>."` with words from a fixed list of ~200 common English words; token is an HMAC (server-random key per process) of the phrase so the server can verify it issued it; expires after 10 minutes.
- `POST /api/clone/consent` (raw `audio/wav` body, any sample rate, mono or stereo, ≤ 10 MB; query `token`) → transcribes with `stt.transcribe(language="en")` → `200 {"ok": true, "consent_id": <uuid>, "heard": str}` if normalized-word overlap ≥ 0.8 **and** all code words and the number are present; else `200 {"ok": false, "heard": str}`. 400 `bad_token`/`expired`. The consent recording itself is kept (`<voice>/consent.wav`) once the voice is saved.
- `POST /api/clone/voice` (multipart: `file` = the sample WAV, `name`, `languages`, `consent_id`) → reuses `library.import_voice` rules (10–30 s, first 30 s kept, 24 kHz mono) with `source: "recorded"` and `consent: {"kind":"spokenPhrase","text":<phrase>,"date":...}`; 400 `consent_required` if `consent_id` is unknown/used/expired. 201 voice JSON.
- `library.py` gains the minimal parameters to support `source`/`consent` other than the attestation default, and copying `consent.wav` into the voice folder; existing behaviour unchanged.

## Web page
- Sidebar: Narrate and Clone lose "Soon".
- **Narrate** (`#/narrate`): text area with character count (20,000 max), import .txt/.md button, voice picker (Studio Default + library voices, each with ▶), language picker (23 languages; languages routed to the slower engine show "slower, higher quality"), Expressiveness slider (0.25–1.0, default 0.5). Generate → paragraph list: each row shows its text, a status (waiting / generating with spinner / ▶ player / error with Retry), and a Regenerate action that allows editing the paragraph text first. Overall progress bar with Cancel. Export menu: WAV, MP3, M4A. `model_missing` → names the model and links to Models. Estimated time shown before generating (characters × measured speed for that backend).
- **Clone** (`#/clone`): 3 steps. (1) Name + languages. (2) Consent: shows the phrase in large text, Record/Stop, sends it, shows "Heard: …"; mismatch → try again (new phrase each attempt). (3) Sample: a short suggested passage to read (in the first selected language if we have one, else English), Record/Stop with a live timer and level meter, must be 10–30 s (auto-stop at 30 s), playback before saving, Save → voice appears in the Library. Mic-denied and no-mic states as in Dictate. Same footer as the Library.
- Voice Library cards gain a "Use in Narrate" action (navigates with the voice preselected) and show "Recorded" vs "Imported" badges.

## Review Focus
1. Network blocked (proxy trick + fresh HOME) → narration in en/sw/zh still works; no file appears in `~/.pkuseg` or the HF cache.
2. Long text (20,000 chars) → paragraphs stream, Cancel stops after the current paragraph, memory stays bounded (only one backend loaded), export joins correctly.
3. Consent cannot be bypassed: replayed token, consent_id reuse, wrong phrase, expired token, `POST /api/clone/voice` without consent — all rejected; foreign Origin blocked.
4. Switching languages between `mlx` and `torch` backends back-to-back → correct audio both times, previous backend unloaded.
5. Voice deleted while a narration that uses it is in progress or being regenerated → clear error, no crash.
