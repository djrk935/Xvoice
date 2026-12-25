"""Text to speech: Chatterbox Multilingual, from the local models dir only, never the network.

Two backends behind synthesize(): "mlx" (chatterbox-multilingual-v3 on mlx-audio, the default) and "torch"
(chatterbox-tts v2 on the CPU, about 5x slower) for the languages it clearly speaks better, measured by a round-trip
sweep (docs/tts-language-quality.md). The voice design models (design.py) are backends here too. One backend is in
memory at a time; one synthesis runs at a time. Both libraries are imported lazily: each takes seconds to load."""
import contextlib
import functools
import gc
import itertools
import os
import re
import tempfile
import threading
import unicodedata
from pathlib import Path
from unittest import mock

import numpy as np

from . import models
from .rpc import RpcError, register

LANGUAGES = {"ar": "Arabic", "da": "Danish", "de": "German", "el": "Greek", "en": "English", "es": "Spanish",
             "fi": "Finnish", "fr": "French", "he": "Hebrew", "hi": "Hindi", "it": "Italian", "ja": "Japanese",
             "ko": "Korean", "ms": "Malay", "nl": "Dutch", "no": "Norwegian", "pl": "Polish", "pt": "Portuguese",
             "ru": "Russian", "sv": "Swedish", "sw": "Swahili", "tr": "Turkish", "zh": "Chinese"}
# docs/tts-language-quality.md, its final block
ROUTING = {"ar": "mlx", "da": "torch", "de": "mlx", "el": "torch", "en": "mlx", "es": "mlx", "fi": "torch", "fr": "mlx",
           "he": "mlx", "hi": "mlx", "it": "mlx", "ja": "torch", "ko": "mlx", "ms": "torch", "nl": "mlx", "no": "torch",
           "pl": "mlx", "pt": "mlx", "ru": "mlx", "sv": "torch", "sw": "torch", "tr": "mlx", "zh": "mlx"}
QUALITY_LIMITED = {"he"}  # the routed backend's sweep error is above 0.35 (Hebrew: 0.59 mlx, 0.49 torch)
# Dub's translator (translate.py) into these: 8 of 20 Swahili lines changed meaning (check batch 2, 6 targets tried)
TRANSLATION_LIMITED = {"sw"}
# 2026-12-22, M1 Pro 16 GB, other work running: 3 paragraphs of 124-136 chars, cloned voice, after a warm-up take
SECONDS_PER_CHAR = {"mlx": 0.09, "torch": 0.44}  # mlx: en 393 chars in 34.7 s; torch: sw 363 chars in 158.5 s
MLX, TOKENIZER, TORCH = "chatterbox-mlx-v3", "s3tokenizer-v2", "chatterbox-multilingual"
DESIGN = {"qwen-design": "qwen3-tts-voicedesign-8bit", "voxcpm": "voxcpm2-8bit"}  # backend kind -> its model
DESIGN_MAX_S = 32  # a runaway take stops just past the 30 s the job keeps: VoxCPM2 needed over 13 GB to decode 60 s
RATE = 24000
MAX_CHUNK = 300  # the most one take is given: 300 English letters' time (~14 s of speech), as _size() counts
GAP = 0.2  # seconds of silence between the pieces of one text
STUDIO_DEFAULT = Path(__file__).parent / "assets" / "studio-default.wav"
_lock = threading.Lock()  # one model job at a time (synthesis, analysis/dub stage, conversion, design); not Whisper's
# whatever takes _lock writes its kind here, so one waiting for it can say what for: (to other kinds, to its own)
HOLDERS = {"narration": ("Narrate", "another narration"), "analysis": ("Analyze & Clone", "another analysis"),
           "conversion": ("the Voice Changer", "another conversion"), "design": ("Design", "another design"),
           "dub": ("Dub", "another dub")}
_holder = ["narration"]
_loaded = None  # the backend in memory, if any

# Where a piece may end, best first: a sentence end (Hindi "।" and Arabic "؟" too) or line break; a clause end
# (Arabic "،" "؛" too); a space; between kana or han characters (Chinese and Japanese have no spaces). Never inside a word.
_CUTS = [re.compile(p) for p in (r"[.!?…।॥؟]+[\"'”’)\]]*\s+|[。！？]+[」』”’）\"']*\s*|\n\s*", r"[,;:،؛]\s+|[，、；：]\s*",
                                 r"\s+", r"(?<=[\u3040-\u30ff\u3400-\u9fff])(?=[\u3040-\u30ff\u3400-\u9fff])")]
_ABBREVIATION = re.compile(r"(?:^|[\s(\"'“‘])(?:[A-Za-z]|Mrs?|Ms|Dr|Prof|St|Jr|Sr|vs)\.$")  # "Dr. Smith", "J. K."
_WIDE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]")  # kana, Han characters, hangul syllables


def _size(text):
    """How long `text` takes to say, in English letters. A kana, Han character or hangul syllable counts 3 (measured
    round trips, 2026-12-22: Chinese 3.4, Korean 2.7, Japanese 2.3 letters' time each): one take of 238 Chinese
    characters, as long to say as ~800 letters, lost its place, dropping and repeating phrases."""
    return len(text) + 2 * len(_WIDE.findall(text))


def _cut(text):
    """Where to end the first piece of `text` (over MAX_CHUNK): the last cut of the best kind that keeps it short."""
    n = sum(s <= MAX_CHUNK for s in itertools.accumulate(map(_size, text[:MAX_CHUNK])))  # the characters that fit
    window = text[:n + 1]  # a cut's trailing space may sit just past them, but nothing else may
    for i, cut in enumerate(_CUTS):
        ends = [m.end() for m in cut.finditer(window) if (m.end() <= n or window[-1].isspace())
                and (i or not _ABBREVIATION.search(window[:m.start() + 1]))]
        if ends:
            return ends[-1]
    space = re.search(r"\s", text)  # a word longer than MAX_CHUNK: whole (synthesize refuses it)
    return space.start() if space else len(text)


def split_text(text):
    """Paragraphs (split at blank lines; dropped if empty or with no letter or digit, like "* * *": the model would
    make words up for them); a paragraph longer than MAX_CHUNK (300 English letters' time, so about 100 Chinese
    characters) becomes pieces within it, cut at sentence ends first. The pieces keep the text as written, apart from
    the ends' whitespace."""
    pieces = []
    for paragraph in re.split(r"\n\s*\n", text):
        rest = paragraph.strip()
        while _size(rest) > MAX_CHUNK:
            end = _cut(rest)
            pieces.append(rest[:end].strip())
            rest = rest[end:].strip()
        pieces.append(rest)
    return [p for p in pieces if any(unicodedata.category(c)[0] in "LN" for c in p)]


def required_models(language):
    _check_language(language)
    return [MLX, TOKENIZER] + ([TORCH] if ROUTING[language] == "torch" else [])


def _check_language(language):
    if language not in LANGUAGES:
        raise RpcError("bad_language", f"Unknown language: {language!r}")


@register("tts.languages")
def languages(params, emit):
    return [{"code": c, "name": n, "backend": ROUTING[c], "models": required_models(c),
             "installed": all(models._installed(m) for m in required_models(c)),
             "seconds_per_char": SECONDS_PER_CHAR[ROUTING[c]], "quality": "limited" if c in QUALITY_LIMITED else "good",
             "translation": "limited" if c in TRANSLATION_LIMITED else "good"}
            for c, n in sorted(LANGUAGES.items(), key=lambda kv: kv[1])]


def _seed():
    return int.from_bytes(os.urandom(4), "little")


def _refuse(*args, **kwargs):
    raise RuntimeError("Voice Studio loads models from its models folder only")


@contextlib.contextmanager
def _local_only(*patches):
    """While a backend loads: pkuseg (Chinese word segmentation, loaded by both backends whatever the language)
    reads its model from the models dir instead of fetching it into ~/.pkuseg; `patches` answer the Hub calls."""
    import spacy_pkuseg
    local = functools.partial(spacy_pkuseg.pkuseg, model_name=str(models.models_dir() / MLX / "spacy_ontonotes"))
    with contextlib.ExitStack() as stack:
        for target, name, value in ((spacy_pkuseg, "pkuseg", local), *patches):
            stack.enter_context(mock.patch.object(target, name, value))
        yield


def mark(watermarker, y, rate=RATE):
    """Perth's watermark on y, with autograd off: Perth's weights ask for gradients, and marking a 10-minute take
    with autograd on peaked 1.1 GB higher in the engine (check batch 2). Narrate, the Voice Changer and Dub mark here."""
    import torch  # perth has imported it already
    with torch.inference_mode():
        return np.asarray(watermarker.apply_watermark(y, sample_rate=rate), np.float32)


class _Mlx:
    kind = "mlx"

    def __init__(self):
        import huggingface_hub
        import mlx.core as mx
        import perth
        from mlx_audio.tts.models.chatterbox import chatterbox, tokenizer

        def s3_tokenizer(repo_id, **kwargs):  # from_pretrained always asks the Hub for it
            if repo_id != models.MANIFEST[TOKENIZER].repo:
                _refuse()
            return str(models.models_dir() / TOKENIZER)

        # its Chinese table is read from the model folder; the Hub is only a fallback
        with _local_only((huggingface_hub, "snapshot_download", s3_tokenizer), (tokenizer, "hf_hub_download", _refuse)):
            self.model = chatterbox.Model.from_pretrained(models.models_dir() / MLX,
                                                          s3_tokenizer_repo=models.MANIFEST[TOKENIZER].repo)
        mx.random.seed(_seed())  # S3Gen's constructor seeds 0: every load would replay the same first take
        self.watermarker = perth.PerthImplicitWatermarker()  # as chatterbox-tts marks its takes; ~3% of the time

    def generate(self, text, language, reference, exaggeration):
        parts = self.model.generate(text, ref_audio=str(reference), lang_code=language, exaggeration=exaggeration,
                                    repetition_penalty=1.2, verbose=False)
        audio = np.concatenate([np.asarray(p.audio, np.float32).reshape(-1) for p in parts])
        return mark(self.watermarker, audio)


class _Torch:
    kind = "torch"

    def __init__(self):
        from huggingface_hub import constants
        # chatterbox's diffusers (0.29), on import, marks the user's Hugging Face cache, or moves old files into it,
        # unless that cache holds this marker: show it a throwaway one
        with tempfile.TemporaryDirectory() as cache, mock.patch.object(constants, "HF_HUB_CACHE", cache):
            Path(cache, "version_diffusers_cache.txt").write_text("1")
            import diffusers.utils.hub_utils  # noqa: F401
        from chatterbox.models.tokenizers import tokenizer
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS
        path = models.models_dir() / TORCH

        def cangjie(repo_id, filename, **kwargs):  # its Chinese table: the copy installed with the model
            if filename != "Cangjie5_TC.json":
                _refuse()
            return str(path / filename)

        with _local_only((tokenizer, "hf_hub_download", cangjie)):
            self.model = ChatterboxMultilingualTTS.from_local(path, "cpu")  # faster than MPS here; marks every take

    def generate(self, text, language, reference, exaggeration):
        wav = self.model.generate(text, language_id=language, audio_prompt_path=str(reference),
                                  exaggeration=exaggeration)
        return wav.squeeze(0).numpy().astype(np.float32)


class _Design:
    """A voice design model on mlx-audio: generate(text, instruct, language) -> (float32 mono, sample rate)."""

    def __init__(self):
        import mlx_audio.utils
        from mlx_audio.tts.utils import load_model
        with _local_only((mlx_audio.utils, "snapshot_download", _refuse)):
            self.model = load_model(models.models_dir() / DESIGN[self.kind])

    def generate(self, text, instruct, language):
        parts = list(self._generate(text, instruct, language))
        return np.concatenate([np.asarray(p.audio, np.float32).reshape(-1) for p in parts]), self.model.sample_rate


class _QwenDesign(_Design):
    kind = "qwen-design"

    def _generate(self, text, instruct, language):
        # 12.5 tokens a second (24 kHz, 1920 samples a token)
        return self.model.generate_voice_design(text=text, instruct=instruct, language=LANGUAGES[language],
                                                max_tokens=int(12.5 * DESIGN_MAX_S))


class _VoxCpm(_Design):
    kind = "voxcpm"

    def _generate(self, text, instruct, language):  # it hears the language in the text
        # it reads "(description)text": a bracket inside the description would end it early and be spoken
        instruct = " ".join(re.sub(r"[()（）]", " ", instruct).split())
        # 6.25 tokens a second (4 latents of 640 samples at 16 kHz). It decodes a whole take at once, and a 26-29 s
        # take peaks near 11.5 GB (M6 check batch): decode in parts if Design makes a 16 GB Mac swap
        return self.model.generate(text=text, instruct=instruct, inference_timesteps=10, cfg_value=2.0,
                                   max_tokens=int(6.25 * DESIGN_MAX_S))


def _unload():
    global _loaded
    if _loaded is not None:
        kind, _loaded = _loaded.kind, None
        gc.collect()  # the models hold reference cycles
        if kind != "torch":
            import mlx.core as mx
            mx.synchronize()
            mx.clear_cache()


def _settle(model):
    """Computes every array `model` holds, here. MLX ties an array not computed yet to the thread that made it, and
    another thread that uses it fails ("There is no Stream(gpu, N) in current thread"). A load computes parameters()
    only, which leaves out names that start with "_" (a Llama rope's _freqs), and a job may run part of a model
    (the Voice Changer: S3Gen alone) in the thread that loaded it."""
    import mlx.core as mx
    from mlx.utils import tree_flatten
    mx.eval([a for _, a in tree_flatten(model) if isinstance(a, mx.array)])


def _backend(kind):
    global _loaded
    if _loaded is None or _loaded.kind != kind:
        _unload()  # first: both would not fit on a 16 GB Mac
        _loaded = {"mlx": _Mlx, "torch": _Torch, "qwen-design": _QwenDesign, "voxcpm": _VoxCpm}[kind]()
        if kind != "torch":
            _settle(getattr(_loaded, "model", None))  # a stand-in (tests) may have none
    return _loaded


def holder(me):
    """What holds _lock, as one of kind `me` waiting for it names it."""
    name, same = HOLDERS[_holder[0]]
    return same if _holder[0] == me else name


def take(lock, what, waiting, cancelled, cancel_error):
    """Acquires `lock`, waited for cancellably (cancelled() -> raise cancel_error()). While it waits,
    waiting(f"Waiting for {what()} to finish"), again whenever that changes: the lock passes from job to job.
    True if it waited."""
    said = None
    while not lock.acquire(blocking=False):
        if (message := f"Waiting for {what()} to finish") != said:
            waiting(said := message)
        if lock.acquire(timeout=0.25):
            break
        if cancelled():
            raise cancel_error()
    return said is not None


@contextlib.contextmanager
def turn(me, cancelled, waiting, cancel_error):
    """_lock for the block, held as `me` (a HOLDERS kind) and waited for as take() does; waiting(None) once it goes
    on or is cancelled, if it waited."""
    try:
        waited = take(_lock, lambda: holder(me), waiting, cancelled, cancel_error)
    except BaseException:
        waiting(None)
        raise
    _holder[0] = me  # before waiting(None): one asking meanwhile must not be told the last holder's name
    try:
        if waited:
            waiting(None)
        yield
    finally:
        _lock.release()


def _cancelled():
    return RpcError("cancelled", "Speech generation cancelled.")


def _gone():
    return RpcError("not_found", "That voice is no longer in the library.")


def synthesize(text, language, reference_wav, expressiveness=0.5, cancelled=None, waiting=None, me="narration"):
    """`text` in `language`, in the voice of `reference_wav` (Studio Default if None): float32 mono at 24 kHz.
    A text over 300 characters is spoken piece by piece (split_text), with a short pause between pieces.
    If it has to wait for another synthesis, an Analyze & Clone or Dub stage or a conversion, waiting(message) says
    so, then waiting(None) once it goes on. `me` (a HOLDERS kind) is what it holds the model as."""
    cancelled = cancelled or (lambda: False)
    _check_language(language)
    if type(expressiveness) not in (int, float) or not 0.25 <= expressiveness <= 1:
        raise RpcError("bad_params", "Expressiveness must be between 0.25 and 1.")
    missing = [models.MANIFEST[m].name for m in required_models(language) if not models._installed(m)]
    if missing:
        names = " and ".join(filter(None, [", ".join(missing[:-1]), missing[-1]]))
        raise RpcError("model_missing", f"Download {names} in Models first.")
    pieces = split_text(text if isinstance(text, str) else "")
    if not pieces:
        raise RpcError("empty_text", "There is no text to speak.")
    if any(_size(p) > MAX_CHUNK for p in pieces):
        raise RpcError("text_too_long", f"A word in this text is longer than {MAX_CHUNK} characters.")
    reference = Path(reference_wav) if reference_wav is not None else STUDIO_DEFAULT

    with turn(me, cancelled, waiting or (lambda message: None), _cancelled):
        audio, gap = [], np.zeros(int(GAP * RATE), np.float32)
        for piece in pieces:
            if cancelled():
                raise _cancelled()
            if not reference.is_file():  # the voice was deleted while this waited or ran
                raise _gone()
            backend = _backend(ROUTING[language])
            try:
                audio += [gap] * bool(audio) + [backend.generate(piece, language, reference, expressiveness)]
            except Exception:
                if reference.is_file():
                    raise
                raise _gone() from None  # ... or while the model loaded
    return np.concatenate(audio)
