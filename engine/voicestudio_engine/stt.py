"""Speech to text: Whisper Large v3 Turbo through mlx-whisper, from the local models dir only.
One transcription at a time (one GPU). mlx-whisper is imported lazily: it takes seconds to load.

Whisper turbo makes words up wherever nobody speaks ("Thank you." over silence, room noise or music, and its
no-speech score is always 0, tested 2026-12-22), so a detector here decides what is speech: no speech, no model;
and a segment Whisper writes where the detector heard none is dropped."""
import functools
import importlib
import os
import subprocess
import threading
import types
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from . import models, transcript, tts
from .rpc import RpcError, register

MODEL = "whisper-large-v3-turbo"
RATE = 16000
FRAME = 512  # the detector's step: 32 ms
FADE = 5  # heard frames a fading word lent the lines Whisper made up after it: 3 or 4; real replies it squeezed had 7+
MAX_RATE = 50  # letters a second of the span of a segment heard in FADE frames or fewer: made-up 50 up, real to 40
MAX_S = 4 * 3600  # decoded audio is held in memory (64 KB a second); longer files are too_long
CHUNK_S = 600  # Whisper takes the spectrogram of all it is given at once: chunks bound its memory
DECODE_TIMEOUT = 600
QUIET_BAND = 10 * np.log10(192 * 8 * 1e-7)  # a band's energy for white noise at -70 dBFS
_lock = threading.RLock()  # re-entrant: an Analyze & Clone stage holds it while it runs Whisper itself


def busy():
    if _lock.acquire(blocking=False):  # an RLock can't say whether another thread holds it
        _lock.release()
        return False
    return True


@register("stt.languages")
def languages(params, emit):
    from mlx_whisper.tokenizer import LANGUAGES
    return sorted(({"code": c, "name": n.title()} for c, n in LANGUAGES.items()), key=lambda l: l["name"])


def _cancelled():
    return RpcError("cancelled", "Transcription cancelled.")


class _Bar:
    """Replaces tqdm inside mlx_whisper.transcribe, which advances it once per 30 s window:
    the window's frames become progress(), and it is the point where a cancel stops the work."""

    def __init__(self, total, progress, cancelled, **_):
        self.total, self.done, self.progress, self.cancelled = total, 0, progress, cancelled

    def update(self, n):
        if self.cancelled():
            raise _cancelled()
        self.done += n
        self.progress(min(1.0, self.done / self.total) if self.total else 1.0, "Transcribing")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _decode(path, cancelled):
    # absolute path so ffmpeg never reads a "proto:" prefix from the file name; first audio stream only
    cmd = [os.environ.get("VS_FFMPEG", "ffmpeg"), "-nostdin", "-v", "error", "-i", str(Path(path).resolve()),
           "-map", "0:a:0", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError as e:  # the program itself can't be run, whatever the file
        raise RpcError("ffmpeg_missing", "Voice Studio can't run ffmpeg.") from e
    audio = np.empty(MAX_S * RATE + 1, np.float32)  # its pages take memory only once written
    buf, n = memoryview(audio).cast("B"), 0
    timer = threading.Timer(DECODE_TIMEOUT, p.kill)
    timer.start()
    try:
        while got := p.stdout.readinto(buf[n:n + (1 << 20)]):  # as ffmpeg writes it, so a cancel stops it
            n += got
            if cancelled():
                raise _cancelled()
        if n == len(buf):
            raise RpcError("too_long", "That file is longer than 4 hours.")
        ok = p.wait() == 0
    finally:
        timer.cancel()
        p.kill()
        p.wait()
        p.stdout.close()
    if not ok or n < 4:
        raise RpcError("unreadable_audio", "No readable audio in that file.")
    return audio[:n // 4]


def _speech(audio):
    """Per 32 ms frame, whether it is speech, and its level (dBFS). Speech is louder than -45 dBFS, rises 10 dB over
    the floor (the quietest within a second either side) in at least 4 of 16 bands (125 Hz-4.1 kHz) at once, isn't
    flat like white or pink noise, and lasts 3 frames or more. Steady noise, hum, tones, notes, chords and clicks
    are not speech (tested 2026-12-22 on those and on English and Spanish speech, whispers, and speech in noise)."""
    n = len(audio) // FRAME
    window = np.hanning(FRAME).astype(np.float32)
    level, bands = np.empty(n, np.float32), np.empty((n, 16), np.float32)
    for i in range(0, n, 4096):  # a block at a time: hours at once would take GBs
        f = audio[i * FRAME:min(i + 4096, n) * FRAME].reshape(-1, FRAME)
        level[i:i + len(f)] = 10 * np.log10(np.square(f).mean(1) + 1e-12)
        power = np.abs(np.fft.rfft(f * window)) ** 2
        bands[i:i + len(f)] = 10 * np.log10(power[:, 4:132].reshape(len(f), 16, 8).sum(2) + 1e-12)
    bands = np.maximum(bands, QUIET_BAND)  # quieter detail (and a tone's leakage) never counts as rising
    floor = sliding_window_view(np.pad(bands, ((31, 31), (0, 0)), mode="edge"), 63, axis=0).min(-1)
    flatness = 10 ** (bands.mean(1) / 10) / (10 ** (bands / 10)).mean(1)  # 1 = the same energy in every band
    v = (level >= -45) & ((bands >= floor + 10).sum(1) >= 4) & (flatness < 0.5)
    three = v[:-2] & v[1:-1] & v[2:]
    v = np.zeros_like(v)
    v[:-2] |= three
    v[1:-1] |= three
    v[2:] |= three
    return v, level


def _language(model, audio, speech):
    """Whisper alone detects from the first 30 s: a quiet or musical intro made it pick English and translate.
    Detect from the 30 s holding the most speech instead."""
    import mlx.core as mx
    from mlx_whisper.audio import N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
    w = N_SAMPLES // FRAME
    heard = np.concatenate([[0], np.cumsum(speech)])
    start = int(np.argmax(heard[w:] - heard[:-w])) * FRAME if len(speech) > w else 0
    mel = log_mel_spectrogram(audio[start:start + N_SAMPLES], model.dims.n_mels, padding=N_SAMPLES)
    _, probs = model.detect_language(pad_or_trim(mel, N_FRAMES, axis=-2).astype(mx.float16))
    return max(probs, key=probs.get)


def _cuts(level, n):
    """Chunk bounds in samples: at most CHUNK_S apart, each cut at the quietest frame of the 30 s before it."""
    cuts, size, search = [0], CHUNK_S * RATE // FRAME, 30 * RATE // FRAME
    while (end := cuts[-1] // FRAME + size) * FRAME < n:
        cuts.append((end - 1 - int(np.argmin(level[end - search:end][::-1]))) * FRAME)  # the latest, if tied
    return cuts + [n]


def _result(language, audio, speech, segments):
    """The transcript of the segments that cover speech: 0.1 s of it, and for a longer segment a tenth of its length,
    at most 0.25 s. A made-up segment can touch the edge of real speech; a real one can be mostly silence, as Whisper
    starts a window's first segment at 0:00 however late the speech comes. Segments are cut at the end of the audio
    (Whisper's last window runs past it), and punctuation alone ("." over a tone) is dropped. So is a line heard in
    FADE frames or fewer whose letters come at MAX_RATE a second of its span or more: Whisper writes a subtitle line
    ("To be continued...") into the last moment of the audio or of a chunk, where the last word's fade lends it the
    speech it needs (measured 2026-12-24). It is caught only while squeezed: with 0.2 s or more of silence after the
    word, Whisper may give it room. The span is Whisper's, not the speech's (it gave a 1.3 s word after fast talk
    0.28 s), so a segment heard in more frames than a fade lends is kept however squeezed. A word cut off in loud
    noise can be heard as little, and is lost."""
    duration, kept = len(audio) / RATE, []
    for s in segments:
        start, end = min(s["start"], duration), min(s["end"], duration)
        heard = speech[int(start * RATE) // FRAME:-(-int(end * RATE) // FRAME)].sum()
        letters = sum(c.isalnum() for c in s["text"])
        squeezed = round(end - start, 3) <= letters / MAX_RATE  # to 1 ms: Whisper's 0.02 s grid then compares exactly
        if heard >= min(8, max(3, (end - start) * RATE / FRAME / 10)) and letters and (heard > FADE or not squeezed):
            kept.append({"start": round(start, 3), "end": round(end, 3), "text": s["text"]})
            if "words" in s:  # transcribe(words=True)
                kept[-1]["words"] = [{"start": round(min(w["start"], duration), 3),
                                      "end": round(min(w["end"], duration), 3), "word": w["word"]} for w in s["words"]]
    segs = transcript.clean(kept)
    return {"language": language, "duration_s": round(duration, 3), "segments": segs,
            "text": "".join(s["text"] for s in kept).strip(), "txt": transcript.to_txt(segs),
            "srt": transcript.to_srt(segs), "vtt": transcript.to_vtt(segs)}


def transcribe(audio, language="auto", progress=None, cancelled=None, words=False):
    """`audio`: a file path (any audio or video ffmpeg reads) or a 16 kHz mono float32 numpy array. words=True gives
    each segment its "words": [{"start", "end", "word"}] (Whisper's word timestamps)."""
    from mlx_whisper.tokenizer import LANGUAGES
    progress = progress or (lambda fraction, message: None)
    cancelled = cancelled or (lambda: False)
    if language != "auto" and language not in LANGUAGES:
        raise RpcError("bad_language", f"Unknown language: {language!r}")
    if not models._installed(MODEL):
        raise RpcError("model_missing", "Download Whisper Large v3 Turbo in Models first.")
    if not isinstance(audio, np.ndarray):
        audio = _decode(audio, cancelled)
    speech, level = _speech(audio) if len(audio) >= 0.3 * RATE else (np.zeros(0, bool), None)
    if not speech.any():
        return _result("" if language == "auto" else language, audio, speech, [])

    tts.take(_lock, lambda: tts.HOLDERS[models.analyzing_kind[0]][0] if models.analyzing.locked()
             else "another transcription", lambda message: progress(0, message), cancelled, _cancelled)
    try:
        progress(0, "Loading model")
        import mlx.core as mx
        mod = importlib.import_module("mlx_whisper.transcribe")  # the module; mlx_whisper.transcribe is the function
        real_tqdm, path, segments, cuts = mod.tqdm, str(models.models_dir() / MODEL), [], _cuts(level, len(audio))
        try:
            if language == "auto":
                language = _language(mod.ModelHolder.get_model(path, mx.float16), audio, speech)
            for a, b in zip(cuts, cuts[1:]):
                mod.tqdm = types.SimpleNamespace(tqdm=functools.partial(_Bar, cancelled=cancelled, progress=(
                    lambda f, m, a=a, b=b: progress((a + f * (b - a)) / len(audio), m))))
                # greedy only: repeated speech fails Whisper's loop check at every temperature, so its hottest try won
                r = mod.transcribe(audio[a:b], path_or_hf_repo=path, language=language,
                                   condition_on_previous_text=False, temperature=0.0, word_timestamps=words)
                # the file's times, cut at the chunk's end: Whisper's last window runs past it, as past a file's end
                shift = lambda d, t=a / RATE, e=b / RATE: dict(d, start=min(d["start"] + t, e),
                                                               end=min(d["end"] + t, e))
                segments += [dict(shift(s), words=[shift(w) for w in s.get("words", [])]) if words else shift(s)
                             for s in r["segments"]]
        finally:
            mod.tqdm = real_tqdm
            mx.synchronize()  # a buffer is freed once the GPU is done with it, and freed buffers stay cached
            mx.clear_cache()  # until cleared: the largest transcription so far would stay in memory while idle
    finally:
        _lock.release()
    return _result(language, audio, speech, segments)
