"""Analyze & Clone (upload): separate the voices from the background (Kim Mel-RoFormer), find the speakers
(Nemotron-3), transcribe the voice stem (Whisper), score each speaker's clean stretches (CAM++ and signal checks),
then assemble a 10-20 s reference of the chosen speaker for the library. Measurements and decisions:
docs/plans/2026-12-23-voice-studio-m4-analyze-clone.md.

An analysis = <VS_RENDERS_DIR>/analyses/<uuid>/ holding analysis.json + stem.wav (the voices, 44.1 kHz) and, once
picked, pick.wav. It runs in a background thread, one at a time; each stage that loads a model runs alone (_alone).
The page polls analyze.get, so a reload picks the job back up."""
import contextlib
import gc
import os
import re
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

import numpy as np

from . import jobs, library, models, stt, transcript, tts
from .rpc import RpcError, register

R44, R16, FRAME = 44100, stt.RATE, stt.FRAME
MAX_S = 3600
WINDOW, HOP = 8 * R44, 4 * R44  # Kim: 8 s windows, 50% Hann overlap-add
KIM, NEMOTRON, CAMPP = "kim-vocal-2-mlx", "nemotron-3-diarization", "campplus-voxceleb"
CAMPP_FILE = "onnx/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
MODELS = (KIM, NEMOTRON, CAMPP, stt.MODEL)
CAMPP_THR = 0.742  # cosine to the chosen speaker's centroid: same voice 0.91-0.93, different 0.17-0.24
CLIP_PILE = 0.004
# overall progress: each stage's share of the time measured on a 30 min upload (Kim 76%, Whisper 21%)
STAGES = {"decode": 0.02, "separate": 0.74, "speakers": 0.02, "transcribe": 0.17, "score": 0.05}
WEIGHTS = {"bg": 0.25, "purity": 0.25, "reverb": 0.20, "floor": 0.10, "pause": 0.05, "rate": 0.05}
CHARS = {"ja", "zh"}  # speaking rate counts characters, not words
WHISPER_CALLS = 12  # most per-unit Whisper checks one auto-pick makes
_run = threading.Lock()  # one analysis at a time
_picked = threading.Lock()  # pick.wav and analysis.json's "pick" change together, and save reads them together
_jobs = jobs.Jobs("analyses", "analysis.json", "analysis", not_found="No such analysis.",
                  interrupted="Voice Studio was closed while this ran. Analyze the file again.",
                  lost=("upload", "mix.wav"), busy="This analysis is still running.",
                  # looked up when called; a stage that failed or was cancelled held its model until the except ended
                  after=lambda: _free_mlx())
new_folder, trash_old = _jobs.new_folder, _jobs.trash_old


def missing():
    """Names of the models Analyze needs that aren't installed."""
    return [models.MANIFEST[m].name for m in MODELS if not models._installed(m)]


def start(folder, file_name):
    """Queues the analysis of folder/upload (the file as uploaded) and returns its id."""
    name = "".join(c for c in str(file_name or "") if unicodedata.category(c)[0] != "C")[:200] or "upload"
    return _jobs.start(folder, {"id": folder.name, "created_at": jobs.now(), "file_name": name, "status": "queued",
                                "stage": "decode", "progress": 0.0, "duration_s": None, "clipped": False,
                                "language": "", "speakers": [], "transcript": []}, _work)


def _cancelled():
    return RpcError("cancelled", "Analysis cancelled.")


_holder = ["another analysis"]  # what holds models.analyzing, as a stage waiting for it names it


def _what(lock, kind):
    """What holds `lock`, as a stage of `kind` waiting for it names it: another stage of its kind by that stage's
    `me`, the rest as tts.holder does."""
    if lock is stt._lock:
        return "a transcription"
    return _holder[0] if tts._holder[0] == kind and models.analyzing.locked() else tts.holder(kind)


@contextlib.contextmanager
def _alone(cancelled, waiting, me="another analysis", kind="analysis"):
    """A stage that loads a model runs with no other model in memory: it waits (cancellably, as tts.take) for a
    synthesis, conversion, design or another analysis's or dub's stage (or auto-pick), then for a transcription to
    finish, holding their locks in that order with models.analyzing between them (taken once it has the model's: one
    still waiting holds nothing Dictate looks at), then unloads TTS and Whisper. waiting(message) says what it waits
    for, waiting(None) that it goes on; `me` is what others of its `kind` ("analysis" or "dub") waiting for this
    stage are told; the rest are told the kind's name (tts.HOLDERS). Whisper's lock is re-entrant: the stage may run
    Whisper itself."""
    held, waited = [], False
    try:
        for lock in (tts._lock, models.analyzing, stt._lock):
            waited |= tts.take(lock, lambda: _what(lock, kind), waiting, cancelled, _cancelled)
            if lock is tts._lock:
                tts._holder[0] = kind
            elif lock is models.analyzing:
                _holder[0], models.analyzing_kind[0] = me, kind
            held.append(lock)
        if waited:
            waiting(None)
        tts._unload()
        _free_whisper()
        yield
    finally:
        for lock in reversed(held):
            lock.release()


def _work(folder, cancel):
    while not _run.acquire(timeout=0.25):  # queued behind another analysis
        if cancel.is_set():
            raise _cancelled()
    try:
        if cancel.is_set():
            raise _cancelled()
        _jobs.update(folder, status="running")
        _analyze(folder, cancel)
    finally:
        _run.release()


# --- the pipeline ---------------------------------------------------------------------------------------------

def _analyze(folder, cancel):
    cancelled = cancel.is_set
    last = [0.0]

    def progress(stage, fraction):
        if cancelled():
            raise _cancelled()
        now = time.monotonic()
        if fraction in (0, 1) or now - last[0] >= 0.5:  # analysis.json at most twice a second
            last[0] = now
            names = list(STAGES)
            done = sum(STAGES[s] for s in names[:names.index(stage)])
            _jobs.update(folder, stage=stage, progress=round(min(1.0, done + STAGES[stage] * fraction), 4))

    alone = lambda: _alone(cancelled, lambda message: _jobs.update(folder, waiting=message))
    with _no_cache():  # freed buffers go back to the system: peaks 1.3-2 GB lower
        progress("decode", 0)
        mix, stem = folder / "mix.wav", folder / "stem.wav"
        duration = _decode(folder / "upload", mix, cancelled)
        (folder / "upload").unlink()
        _jobs.update(folder, duration_s=round(duration, 3), clipped=bool(_clip_pile(mix) > CLIP_PILE))

        progress("separate", 0)
        with alone():
            _separate(mix, stem, lambda f: progress("separate", f), cancelled)
        mix16, stem16 = stt._decode(mix, cancelled), stt._decode(stem, cancelled)
        mix.unlink()

        progress("speakers", 0)
        with alone():
            turns, talk = _speakers(_diarize(mix16))

        progress("transcribe", 0)
        with alone():
            try:
                language, own, segments = _transcribe(stem16, turns, talk, progress, cancelled)
            finally:
                _free_whisper()

        progress("score", 0)
        with alone():
            speakers = _score(stem16, mix16, turns, talk, segments, own, lambda f: progress("score", f))
        _jobs.update(folder, status="done", stage="score", progress=1.0, language=language, speakers=speakers,
                transcript=[{k: s[k] for k in ("start", "end", "text", "speaker")} for s in segments])


def _ffmpeg(cmd, cancelled):
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:  # the program itself can't be run, whatever the file
        raise RpcError("ffmpeg_missing", "Voice Studio can't run ffmpeg.") from e
    try:
        while p.poll() is None:
            if cancelled():
                raise _cancelled()
            time.sleep(0.1)
    finally:
        p.kill()
        p.wait()
    return p.returncode


def _decode(src, dst, cancelled, max_s=None, channels=1):
    """src's first audio stream as 44.1 kHz float32 WAV of `channels` channels (ffmpeg's down- or upmix) at dst, from
    the file's start: sound that starts after the picture gets silence before it, so a dub stays in time with the
    picture; its length in seconds (too_long over max_s, MAX_S if None)."""
    import soundfile as sf
    max_s = max_s or MAX_S
    # absolute path so ffmpeg never reads a "proto:" prefix from the file name; a second past the limit tells
    # a too-long file without decoding all of it
    cmd = [os.environ.get("VS_FFMPEG", "ffmpeg"), "-nostdin", "-v", "error", "-y", "-i", str(Path(src).resolve()),
           "-map", "0:a:0", "-af", "aresample=first_pts=0", "-ac", str(channels), "-ar", str(R44),
           "-t", str(max_s + 1), "-c:a", "pcm_f32le", str(dst)]
    ok = _ffmpeg(cmd, cancelled) == 0
    try:
        frames = sf.info(str(dst)).frames if ok else 0
    except RuntimeError:
        frames = 0
    if frames < R44 // 10:
        raise RpcError("unreadable_audio", "No readable audio in that file.")
    if frames > max_s * R44:
        raise RpcError("too_long", f"That file is longer than {max_s // 60} minutes.")
    return frames / R44


def _clip_pile(path, block=1 << 20):
    """Clipping that survives a lossy codec: amplitude-histogram mass above its running minimum (100 bins over
    10-100% of the peak). Speech's amplitude density falls with amplitude; clipping piles samples up at the clip
    level. Read a block at a time: an hour is 635 MB."""
    import soundfile as sf
    peak = max((float(np.abs(b).max()) for b in sf.blocks(str(path), block, dtype="float32") if len(b)), default=0)
    if peak <= 0:
        return 0.0
    h, n = np.zeros(100), 0
    for b in sf.blocks(str(path), block, dtype="float32"):
        h += np.histogram(np.abs(b), bins=100, range=(0.1 * peak, peak))[0]
        n += len(b)
    return float((h - np.minimum.accumulate(h)).sum() / n)


def _ola_stream(fn, src, dst, progress, cancelled, chunk=WINDOW, hop=HOP):
    """Overlap-add of fn over chunk-long Hann windows every hop samples, file to file: the file start is not faded
    in nor the last window out, and only one window of output is held (memory stays flat on an hour).
    fn: float32 [chunk] -> [chunk] for a mono file, [chunk, channels] -> [chunk, channels] otherwise; the output
    has the source's channels. Stops within one window of a cancel."""
    import soundfile as sf
    base = np.hanning(chunk + 2)[1:-1]
    with sf.SoundFile(str(src)) as f, sf.SoundFile(str(dst), "w", f.samplerate, f.channels, "FLOAT") as g:
        n, ch = f.frames, () if f.channels == 1 else (f.channels,)
        starts = list(range(0, max(1, n - chunk + hop), hop))
        # indexed from the current window's start; the weights broadcast over channels
        acc, wacc = np.zeros((chunk, *ch)), np.zeros((chunk, *(1 for _ in ch)))
        for i, s in enumerate(starts):
            if cancelled():
                raise _cancelled()
            f.seek(s)
            p = f.read(chunk, dtype="float32")
            v, last = len(p), s == starts[-1]
            y = fn(np.pad(p, [(0, chunk - v)] + [(0, 0)] * len(ch)))[:v]
            w = base[:v].copy()
            if s == 0:
                w[:chunk // 2] = 1.0
            if last:
                w[min(v, chunk // 2):] = 1.0
            w = w.reshape(v, *wacc.shape[1:])
            acc[:v] += y * w
            wacc[:v] += w
            k = v if last else hop  # samples no later window will touch
            g.write((acc[:k] / np.maximum(wacc[:k], 1e-9)).astype(np.float32))
            acc, wacc = (np.concatenate([a[hop:], np.zeros_like(a[:hop])]) for a in (acc, wacc))
            progress((i + 1) / len(starts))


_cache = {"jobs": 0, "limit": None}  # jobs running with MLX's buffer cache off; the limit before the first of them
_cache_lock = threading.Lock()


@contextlib.contextmanager
def _no_cache():
    """MLX's buffer cache off while a job runs (an analysis or a conversion). The limit is process-wide and jobs
    overlap, so the first job in saves it and the last one out restores it."""
    import mlx.core as mx
    with _cache_lock:
        if not _cache["jobs"]:
            _cache["limit"] = mx.set_cache_limit(0)
        _cache["jobs"] += 1
    try:
        yield
    finally:
        with _cache_lock:
            _cache["jobs"] -= 1
            if not _cache["jobs"]:
                mx.set_cache_limit(_cache["limit"])
        mx.clear_cache()


def _free_mlx():
    import mlx.core as mx
    gc.collect()  # the models hold reference cycles
    mx.synchronize()
    mx.clear_cache()


def _kim():
    """fn(window) -> the voices in it, from Kim Mel-RoFormer, which takes and gives [batch, 2, samples]: a stereo
    window [samples, 2] goes in as it is; a mono one goes in as a stereo duplicate and comes out channels averaged."""
    import mlx.core as mx
    from mlx_audio.sts.models.mel_roformer import MelRoFormer, MelRoFormerConfig
    model = MelRoFormer.from_pretrained(str(models.models_dir() / KIM), config=MelRoFormerConfig.kim_vocal_2())

    def fn(piece):
        stereo = piece.ndim == 2
        y = model(mx.array(np.ascontiguousarray(piece.T[None]) if stereo
                           else np.repeat(piece[None, None, :], 2, axis=1)))
        mx.eval(y)
        y = np.array(y.astype(mx.float32))[0]
        return y.T if stereo else y.mean(0)
    return fn


def _separate(src, dst, progress, cancelled):
    fn = _kim()
    try:
        _ola_stream(fn, src, dst, progress, cancelled)
    finally:
        del fn
        _free_mlx()


def _diarize(x16):
    """(start, end, speaker) turns from Nemotron-3 (bf16) on 16 kHz audio."""
    from mlx_audio.vad import load
    model = load(str(models.models_dir() / NEMOTRON), strict=True)
    try:
        r = model.generate(np.asarray(x16, np.float32), sample_rate=R16, threshold=0.5, min_duration=0.2,
                           merge_gap=0.5)
        return [(float(s.start), float(s.end), int(s.speaker)) for s in r.segments]
    finally:
        del model
        _free_mlx()


def _speakers(turns):
    """Turns relabelled 1..N by talk time (most first); a speaker with under 1 s in all is dropped (noise)."""
    talk = {}
    for s, e, k in turns:
        talk[k] = talk.get(k, 0.0) + e - s
    ranked = [k for k in sorted(talk, key=lambda k: -talk[k]) if talk[k] >= 1.0]
    label = {k: i + 1 for i, k in enumerate(ranked)}
    return sorted((s, e, label[k]) for s, e, k in turns if k in label), {label[k]: talk[k] for k in ranked}


def _owner(start, end, turns):
    """The speaker whose turns overlap [start, end] most, or None."""
    overlap = {}
    for s, e, k in turns:
        overlap[k] = overlap.get(k, 0.0) + max(0.0, min(end, e) - max(start, s))
    best = max(overlap, key=overlap.get, default=None)
    return best if best is not None and overlap[best] > 0 else None


def _speaker_audio(x16, turns, k, seconds=60):
    """Speaker k's longest turns, joined, up to `seconds`: enough to tell their language, never an hour in memory."""
    out, n = [], 0
    for s, e, j in sorted(turns, key=lambda t: t[0] - t[1]):
        if j == k and n < seconds * R16:
            out.append(x16[int(s * R16):int(e * R16)])
            n += len(out[-1])
    return np.concatenate(out) if out else np.zeros(0, np.float32)


def _language(x16):
    """The language Whisper hears in x16 (16 kHz), from its 30 s holding the most speech; '' under 5 s of speech
    (too little to tell, and a wrong guess costs a whole extra transcription)."""
    import mlx.core as mx
    from mlx_whisper.transcribe import ModelHolder
    speech = stt._speech(x16)[0] if len(x16) >= R16 else np.zeros(0, bool)
    if speech.sum() * FRAME < 5 * R16:
        return ""
    with stt._lock:
        return stt._language(ModelHolder.get_model(str(models.models_dir() / stt.MODEL), mx.float16), x16, speech)


def _transcribe(stem16, turns, talk, progress, cancelled):
    """(the main talker's language, {speaker: language}, transcript segments with their speaker). Each speaker's
    language is told from their own speech; the file is transcribed once per language, and each segment kept from
    the pass in its speaker's language (unowned segments: the main talker's)."""
    own = {k: _language(_speaker_audio(stem16, turns, k)) for k in talk}  # talk: the main talker first
    passes = list(dict.fromkeys(l for l in own.values() if l)) or ["auto"]
    segments = []
    for i, lang in enumerate(passes):
        t = stt.transcribe(stem16, lang, lambda f, m, i=i: progress("transcribe", (i + f) / len(passes)), cancelled)
        if i == 0:
            language = t["language"]
            own = {k: l or language for k, l in own.items()}
        for s in t["segments"]:
            k = _owner(s["start"], s["end"], turns)
            if len(passes) == 1 or own.get(k, language) == lang:
                segments.append(dict(s, speaker=k))
    return language, own, sorted(segments, key=lambda s: s["start"])


def _free_whisper():
    from mlx_whisper.transcribe import ModelHolder
    with stt._lock:
        ModelHolder.model = ModelHolder.model_path = None
    _free_mlx()


# --- scoring ----------------------------------------------------------------------------------------------------

def _lufs(x, rate):
    import pyloudnorm as pyln
    if len(x) < 0.5 * rate:
        return -99.0
    v = pyln.Meter(rate).integrated_loudness(np.asarray(x, np.float64))
    return float(v) if np.isfinite(v) else -99.0


def _frame_db(x, n=FRAME):
    m = len(x) // n
    return 10 * np.log10(np.square(x[:m * n].reshape(m, n).astype(np.float64)).mean(1) + 1e-12)


def _offset_drop(v, speech):
    """Median level drop (dB) from the last speech frame to 200 ms later, over speech runs >= 0.3 s that end in a
    pause >= 0.25 s. Dry speech falls fast; a reverberant tail falls slowly. NaN if no run qualifies."""
    level = _frame_db(v, 160)
    drops = []
    for e in np.flatnonzero(np.diff(speech.astype(np.int8)) == -1):
        if speech[max(0, e - 9):e + 1].all() and len(speech[e + 1:e + 9]) == 8 and not speech[e + 1:e + 9].any():
            t0 = (e + 1) * FRAME // 160  # first non-speech 10 ms frame
            if t0 + 20 < len(level):
                drops.append(level[t0 - 3:t0].max() - level[t0 + 20])
    return float(np.median(drops)) if drops else float("nan")


def _subtract(spans, cuts):
    for c0, c1 in cuts:
        spans = [q for a, b in spans for q in ((a, min(b, c0)), (max(a, c1), b)) if q[1] - q[0] > 0]
    return spans


def _units(spk, turns, speech, n16):
    """spk's units: their turns less 0.3 s around anyone else's, split at pauses >= 0.25 s; 1-12 s of speech, kept
    with 0.05 s before and 0.10 s after (none where a longer stretch was cut, so units never overlap). `region`:
    which of those stretches a unit came from."""
    regions = sorted(_subtract([(s, e) for s, e, k in turns if k == spk],
                               [(s - 0.3, e + 0.3) for s, e, k in turns if k != spk]))
    fs = FRAME / R16
    gap = int(np.ceil(0.25 / fs))
    out = []
    for ri, (a, b) in enumerate(regions):
        f0, f1 = int(np.ceil(a / fs)), int(b / fs)
        sp = speech[f0:f1]
        if not sp.any():
            continue
        d = np.diff(np.concatenate([[0], sp.astype(np.int8), [0]]))
        merged = []
        for s, e in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
            if merged and s - merged[-1][1] < gap:
                merged[-1][1] = e
            else:
                merged.append([s, e])
        todo = [(s, e, 0.05, 0.10) for s, e in merged]
        while todo:
            s, e, before, after = todo.pop(0)
            if (e - s) * fs > 12:  # split at the longest pause inside, else in the middle
                d2 = np.diff(np.concatenate([[1], sp[s:e].astype(np.int8), [1]]))
                gs, ge = np.flatnonzero(d2 == -1), np.flatnonzero(d2 == 1)
                m = s + (gs[np.argmax(ge - gs)] + ge[np.argmax(ge - gs)]) // 2 if len(gs) else (s + e) // 2
                todo[:0] = [(s, m, before, 0.0), (m, e, 0.0, after)]
                continue
            if (e - s) * fs >= 1.0:
                st, en = (f0 + s) * fs, (f0 + e) * fs
                out.append({"start": float(max(a, st - before)), "end": float(min(b, en + after)), "region": ri})
    return [u for u in out if u["end"] * R16 <= n16]


def _embedder():
    """embed(16 kHz audio) -> its L2-normalised CAM++ embedding (zeros if too short to embed)."""
    import sherpa_onnx as so
    config = so.SpeakerEmbeddingExtractorConfig(model=str(models.models_dir() / CAMPP / CAMPP_FILE), num_threads=4)
    extractor = so.SpeakerEmbeddingExtractor(config)

    def embed(x):
        s = extractor.create_stream()
        s.accept_waveform(R16, np.ascontiguousarray(x, np.float32))
        s.input_finished()
        if not extractor.is_ready(s):
            return np.zeros(extractor.dim, np.float32)
        e = np.array(extractor.compute(s), np.float32)
        return e / (np.linalg.norm(e) + 1e-9)
    return embed


def _ramp(x, lo, hi):
    return float(np.clip((x - lo) / (hi - lo), 0, 1))


def unit_score(sig):
    """Weighted geometric mean of the sub-scores (0 bad .. 1 good), each floored at 0.05."""
    q = {"bg": _ramp(sig["bg_snr_db"], 0, 30), "floor": _ramp(sig["floor_gap_db"], 15, 60),
         "purity": _ramp(sig["purity"], 0.4, 0.85), "pause": 1 - _ramp(sig["pause_ratio"], 0.3, 0.7),
         "rate": 1 - _ramp(sig["rate_outlier"], 0, 1), "reverb": _ramp(sig["offset_drop_db"], 10, 60)}
    return float(np.exp(sum(w * np.log(max(q[k], 0.05)) for k, w in WEIGHTS.items()) / sum(WEIGHTS.values())))


def _words(segments, start, end, language):
    """Words (characters in Chinese and Japanese) the transcript puts in [start, end], shared pro rata."""
    n = 0.0
    for s in segments:
        span = max(1e-3, s["end"] - s["start"])
        part = max(0.0, min(end, s["end"]) - max(start, s["start"])) / span
        if part:
            n += part * (len(s["text"].replace(" ", "")) if language in CHARS else len(s["text"].split()))
    return n


def _gate(length, purity, sims, k):
    """Why a unit of speaker k can't be used (the first failing check), or None: under 2 s; a 3 s stretch of it
    unlike k (purity); unlike k as a whole (CAM++); or more like someone else."""
    return ("short" if length < 2 else "purity" if purity < 0.5 else "speaker_check" if sims.get(k, 0.0) < CAMPP_THR
            else "other_speaker" if max(sims, key=sims.get) != k else None)


def _verdict(length, purity, sims, k):
    """A unit's passed and reason fields; a short unit that passes every other check also says only_short (Dub's
    fallback reference may use it: a minor speaker often talks only in short sentences)."""
    reason = _gate(length, purity, sims, k)
    if reason is None:
        return {"passed": True}
    return {"passed": False, "reason": reason,
            **({"only_short": True} if reason == "short" and _gate(2, purity, sims, k) is None else {})}


def _score(stem16, mix16, turns, talk, segments, languages, progress):
    """Every speaker's card: their units, each scored and gated, and the card's quality, snippets and verdict."""
    embed = _embedder()
    n = min(len(stem16), len(mix16))
    stem16, bg16 = stem16[:n], mix16[:n] - stem16[:n]
    g = 10 ** ((-23 - _lufs(stem16, R16)) / 20) if _lufs(stem16, R16) > -90 else 1.0
    speech, level = stt._speech((stem16 * g).astype(np.float32))  # level-normalised: its floor is absolute
    speech = speech.astype(bool)
    units = {k: _units(k, turns, speech, len(stem16)) for k in talk}
    total, done = sum(map(len, units.values())) or 1, 0
    emb = {}
    for k, us in units.items():
        for u in us:
            progress(0.3 * len(emb) / total)  # the first 30%: a cancel stops it here too
            emb[id(u)] = embed(stem16[int(u["start"] * R16):int(u["end"] * R16)])
    centroids = {}
    for k, us in units.items():
        es = [emb[id(u)] for u in us if u["end"] - u["start"] >= 2]
        if es:
            c = np.mean(es, 0)
            centroids[k] = c / (np.linalg.norm(c) + 1e-9)
    cards = []
    for k, us in units.items():
        sigs = []
        for u in us:
            progress(0.3 + 0.7 * done / total)
            done += 1
            fa, fb = int(u["start"] * R16) // FRAME, int(u["end"] * R16) // FRAME
            sp, v, bg = speech[fa:fb], stem16[fa * FRAME:fb * FRAME], bg16[fa * FRAME:fb * FRAME]
            pv, pb = (10 ** (_frame_db(v)[sp] / 10)).sum(), (10 ** (_frame_db(bg)[sp] / 10)).sum()
            sims = {j: float(emb[id(u)] @ c) for j, c in centroids.items()}
            windows = [embed(v[s:s + 3 * R16]) for s in range(0, max(1, len(v) - 3 * R16 + 1), 3 * R16 // 2)
                       if sp[s // FRAME:(s + 3 * R16) // FRAME].sum() * FRAME >= 1.5 * R16]
            purity = min(float(w @ centroids[k]) for w in windows) if windows and k in centroids else sims.get(k, 0.0)
            tail = min(len(stem16), fb * FRAME + R16 // 2)
            speech_s = float(sp.sum() * FRAME / R16)
            sigs.append({"bg_snr_db": float(10 * np.log10((pv + 1e-12) / (pb + 1e-12))),
                         "floor_gap_db": float(np.clip(np.percentile(level[fa:fb][sp], 90) -
                                                       np.percentile(level[fa:fb], 10), 0, 80)) if sp.any() else 0.0,
                         "purity": purity, "pause_ratio": float(1 - sp.mean()) if len(sp) else 1.0,
                         "rate": _words(segments, u["start"], u["end"], languages[k]) / max(0.5, speech_s),
                         "offset_drop_db": _offset_drop(stem16[fa * FRAME:tail] * g, speech[fa:tail // FRAME]),
                         "sims": sims})
        drops = [s["offset_drop_db"] for s in sigs if np.isfinite(s["offset_drop_db"])]
        q1, q3 = np.percentile([s["rate"] for s in sigs], [25, 75]) if sigs else (0, 0)
        iqr = max(q3 - q1, 1e-6)
        out = []
        for u, s in zip(us, sigs):
            if not np.isfinite(s["offset_drop_db"]):  # no pause to measure in it: the speaker's median, else bad
                s["offset_drop_db"] = float(np.median(drops)) if drops else 10.0
            s["rate_outlier"] = float(max(0, q1 - 1.5 * iqr - s["rate"], s["rate"] - q3 - 1.5 * iqr) / iqr)
            out.append({"start": round(u["start"], 3), "end": round(u["end"], 3), "score": round(unit_score(s), 4),
                        **_verdict(u["end"] - u["start"], s["purity"], s["sims"], k),
                        "bg_snr_db": round(s["bg_snr_db"], 1), "region": u["region"]})
        passing = sorted((u for u in out if u["passed"]), key=lambda u: -u["score"])
        cards.append({"id": k, "talk_s": round(talk[k], 1), "language": languages[k],
                      "quality": round(100 * float(np.mean([u["score"] for u in passing[:3]]))) if passing else 0,
                      "enough": bool(sum(u["end"] - u["start"] for u in passing) >= 10),
                      "snippets": [{"start": u["start"], "end": round(min(u["end"], u["start"] + 6), 3)}
                                   for u in passing[:3]],
                      "units": out})
    progress(1)
    return cards


# --- picking the reference --------------------------------------------------------------------------------------

def _length(us):
    return sum(u["end"] - u["start"] for u in us) - 0.02 * max(0, len(us) - 1)  # 20 ms crossfades


def assemble(units, dropped=()):
    """The auto-pick from a speaker's units (in time order): the best continuous run of passing units of 6-12 s,
    filled to 10 s with the best other passing units, then extended only with units at bg_snr >= 25 dB scoring
    >= 0.9 x the run's, up to 20 s. Units in `dropped` are skipped. The run comes first, the rest best first: the
    voice models hear only the reference's first 6 s (T3) and 10 s (S3Gen)."""
    ok = lambda u: u["passed"] and (u["start"], u["end"]) not in dropped
    mean = lambda us: sum(u["score"] * (u["end"] - u["start"]) for u in us) / sum(u["end"] - u["start"] for u in us)
    runs = [[]]
    for u in units:  # consecutive passing units of one region, nothing failed between them
        if not ok(u):
            runs.append([])
        elif runs[-1] and runs[-1][-1]["region"] == u["region"]:
            runs[-1].append(u)
        else:
            runs.append([u])
    heads = [r[i:j] for r in runs for i in range(len(r)) for j in range(i + 1, len(r) + 1)
             if 6 <= _length(r[i:j]) <= 12]
    passing = [u for u in units if ok(u)]
    if not passing:
        return []
    # shortcut: with no 6 s run the longest passing unit leads; the spike's vlogs never needed it
    head = max(heads, key=lambda h: (round(mean(h), 4), _length(h))) if heads else [
        max(passing, key=lambda u: u["end"] - u["start"])]
    chosen, head_score = list(head), mean(head)
    rest = sorted((u for u in passing if u not in chosen), key=lambda u: -u["score"])
    for u in rest:
        if _length(chosen) >= 10:
            break
        if _length(chosen + [u]) <= 20:
            chosen.append(u)
    for u in rest:
        if u not in chosen and u["bg_snr_db"] >= 25 and u["score"] >= 0.9 * head_score and _length(chosen + [u]) <= 20:
            chosen.append(u)
    return chosen


def _stem(folder, start, end):
    import soundfile as sf
    return sf.read(str(folder / "stem.wav"), start=int(start * R44), stop=int(end * R44), dtype="float32")[0]


def _to16(x):
    from scipy.signal import resample_poly
    return resample_poly(x, 160, 441).astype(np.float32)


def _whisper_unit(x16):
    """Whisper's verdict on one unit: (language, text, duration-weighted avg_logprob, max compression ratio)."""
    import mlx_whisper
    with stt._lock:
        r = mlx_whisper.transcribe(x16, path_or_hf_repo=str(models.models_dir() / stt.MODEL), language=None,
                                   condition_on_previous_text=False, temperature=0.0, verbose=None)
    segs = r["segments"]
    dur = np.array([max(1e-3, s["end"] - s["start"]) for s in segs])
    logprob = np.array([s["avg_logprob"] for s in segs])
    return {"language": r["language"], "text": r["text"].strip(),
            "avg_logprob": float((logprob * dur).sum() / dur.sum()) if segs else -5.0,
            "compression": float(max(s["compression_ratio"] for s in segs)) if segs else 0.0}


def _heard_well(w, language):
    return (w["avg_logprob"] >= -1 and w["compression"] <= 2.4 and any(c.isalpha() for c in w["text"])
            and "♪" not in w["text"] and (not language or w["language"] == language))


def _auto_pick(folder, speaker, language, cancelled):
    """assemble(), then Whisper on each chosen unit (at most WHISPER_CALLS): a unit it hears badly, or in another
    language, is dropped and the pick refilled. Stops between units once cancelled() (the page is gone)."""
    heard, dropped = {}, set()
    try:
        while True:
            chosen = assemble(speaker["units"], dropped)
            todo = [u for u in chosen if (u["start"], u["end"]) not in heard]
            if not todo:
                break
            for u in todo:
                key = (u["start"], u["end"])
                if len(heard) >= WHISPER_CALLS:  # unchecked units are never used
                    dropped.add(key)
                    continue
                if cancelled():
                    raise RpcError("cancelled", "Pick cancelled.")
                heard[key] = _heard_well(_whisper_unit(_to16(_stem(folder, *key))), language)
                if not heard[key]:
                    dropped.add(key)
    finally:
        _free_whisper()
    if _length(chosen) < 10:
        raise RpcError("not_enough_speech", "Not enough clean speech to clone.")
    return [(u["start"], u["end"]) for u in chosen]


def _join(pieces, xf=int(0.02 * R44)):
    fade = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, xf))).astype(np.float32)
    out = pieces[0].copy()
    for p in pieces[1:]:
        n = min(xf, len(out), len(p))
        out[-n:] = out[-n:] * (1 - fade[:n]) + p[:n] * fade[:n]
        out = np.concatenate([out, p[n:]])
    return out


def _check_spans(spans, duration):
    """The spans as (start, end) floats, in the order given (the first is what the voice models hear most).
    Comparisons alone rule out NaN, infinities and huge integers."""
    if not (isinstance(spans, list) and 0 < len(spans) <= 100 and all(
            isinstance(s, list) and len(s) == 2 and all(type(x) in (int, float) for x in s)
            and 0 <= s[0] and s[0] + 0.5 <= s[1] <= duration for s in spans)):
        raise RpcError("bad_params", "Choose segments of at least half a second, as [start, end] seconds within "
                                     "the file.")
    spans = [(float(a), float(b)) for a, b in spans]
    ordered = sorted(spans)
    if any(b > c for (_, b), (c, _) in zip(ordered, ordered[1:])):
        raise RpcError("bad_params", "Chosen segments may not overlap.")
    return spans


@register("analyze.pick")
def pick(params, emit):
    folder, a = _jobs.find(params.get("id"))
    if a["status"] != "done":
        raise RpcError("not_ready", "The analysis hasn't finished.")
    speaker = next((s for s in a["speakers"] if s["id"] == params.get("speaker")), None)
    if speaker is None:
        raise RpcError("not_found", "No such speaker.")
    if params.get("units") is None:
        if not speaker["enough"]:
            raise RpcError("not_enough_speech", "Not enough clean speech to clone.")
        cancelled = emit.cancelled if emit else lambda: False
        with _alone(cancelled, lambda m: emit and emit(0, m or ""), "another choice of segments"):
            spans = _auto_pick(folder, speaker, speaker["language"], cancelled)
    else:
        spans = _check_spans(params["units"], a["duration_s"])
    seconds = sum(b - a_ for a_, b in spans) - 0.02 * (len(spans) - 1)
    if seconds < 10:
        raise RpcError("too_short", "Choose at least 10 seconds.")
    if seconds > 30:
        raise RpcError("too_long", "Choose at most 30 seconds.")
    warnings = []
    passed = [(u["start"], u["end"]) for u in speaker["units"] if u["passed"]]
    if not all(any(s <= a_ and b <= e for s, e in passed) for a_, b in spans):
        warnings.append("Some chosen segments didn't pass the checks.")
    if a["clipped"]:
        warnings.append("This recording may be clipped.")
    import soundfile as sf
    x = _join([_stem(folder, a_, b) for a_, b in spans])
    x = np.clip(x * 10 ** ((-27 - _lufs(x, R44)) / 20), -1, 1) if _lufs(x, R44) > -90 else x
    units = [[round(a_, 3), round(b, 3)] for a_, b in spans]
    with _picked:
        if emit and emit.cancelled():  # the page that asked is gone: never replace the pick another page shows
            raise RpcError("cancelled", "Pick cancelled.")
        tmp = folder / "pick.tmp.wav"
        sf.write(str(tmp), x, R44, subtype="PCM_16")
        os.replace(tmp, folder / "pick.wav")
        _jobs.update(folder, pick={"speaker": speaker["id"], "units": units})
    return {"units": units, "duration_s": round(len(x) / R44, 3), "warnings": warnings}


def save(aid, name, languages, consent, speaker=None, units=None):
    """The picked reference into the library as an uploaded voice. `speaker` and `units` are the pick the page
    shows: if another tab (or a pick the page left running) has replaced it since, nothing is saved."""
    if consent is not True:
        raise RpcError("consent_required", "Confirm you have permission to clone this voice.")
    with _picked:
        folder, a = _jobs.find(aid)
        if not (folder / "pick.wav").is_file():
            raise RpcError("not_ready", "Choose the segments first.")
        if a.get("pick") != {"speaker": speaker, "units": units}:
            raise RpcError("pick_changed", "These segments were changed in another window. Listen again, then save.")
        return library.import_voice(folder / "pick.wav", name, languages, True, source="uploaded")


# --- the rest of the API ------------------------------------------------------------------------------------------

@register("analyze.get")
def get(params, emit):
    return _jobs.find(params.get("id"))[1]


@register("analyze.list")
def list_analyses(params, emit):
    return _jobs.list(("id", "created_at", "status", "file_name"))


@register("analyze.cancel")
def cancel(params, emit):
    _jobs.cancel(params.get("id"))
    return {}


@register("analyze.delete")
def delete(params, emit):
    _jobs.delete(params.get("id"))
    return {}


def audio(aid, start, end):
    """WAV bytes of the voices from start to end seconds (at most 30 s) of a finished analysis."""
    import io
    import soundfile as sf
    folder, a = _jobs.find(aid)
    try:
        start, end = float(start), float(end)
    except (TypeError, ValueError):
        raise RpcError("not_found", "No such range.") from None
    if a["status"] != "done" or not (0 <= start < end <= a["duration_s"] and end - start <= 30):
        raise RpcError("not_found", "No such range.")
    buf = io.BytesIO()
    sf.write(buf, _stem(folder, start, end), R44, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def pick_path(aid):
    path = _jobs.find(aid)[0] / "pick.wav"
    if not path.is_file():
        raise RpcError("not_found", "Nothing picked yet.")
    return path


EXPORTS = {"txt": ("text/plain", transcript.to_txt), "srt": ("application/x-subrip", transcript.to_srt),
           "vtt": ("text/vtt", transcript.to_vtt)}


def export_transcript(aid, fmt):
    """(text, file name, ASCII file name) of the transcript as `fmt`, each line led by "Speaker N: "."""
    if fmt not in EXPORTS:
        raise RpcError("bad_params", "Export as txt, srt or vtt.")
    _, a = _jobs.find(aid)
    if a["status"] != "done":
        raise RpcError("not_ready", "The analysis hasn't finished.")
    segments = [dict(s, text=f"Speaker {s['speaker']}: {s['text'].strip()}" if s["speaker"] else s["text"])
                for s in a["transcript"]]
    # no quotes, path separators or control characters: they could end the header, or the file name, early
    title = "".join(" " if unicodedata.category(c)[0] == "C" else c for c in Path(a["file_name"]).stem
                    if c not in "\"'/\\:")
    title = " ".join(title.split())[:80].strip(" .")
    plain = " ".join(re.sub(r"[^A-Za-z0-9 _-]", "", unicodedata.normalize("NFKD", title)).split())
    return EXPORTS[fmt][1](segments), *[f"{t or 'transcript'}.{fmt}" for t in (title, plain)]
