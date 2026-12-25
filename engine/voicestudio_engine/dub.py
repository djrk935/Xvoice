"""Dub: a video or audio file of people speaking (up to 60 min), every speaker re-voiced in another language in their
own cloned voice, over the original background sound. Measurements and decisions:
docs/plans/2026-12-23-voice-studio-m7-dub.md.

A dub = <VS_RENDERS_DIR>/dubs/<uuid>/ holding job.json, source (the file as uploaded, kept for a video),
input.wav (the file, 44.1 kHz stereo), vocals.wav (its voices, Kim on the stereo pair), stem.wav (their channel mean),
turns.json, transcript.json, lines.json, ref-<k>.wav (each speaker's reference), line-<n>.wav (each line's take,
24 kHz) and dub.wav (plus dub.mp4 for a video). A file is written as *.part.* and renamed whole once complete, so a
restarted job never reads half of one. The job runs as stages (STAGES) in a background thread, one dub at a time; a
restarted engine resumes it from the first stage not done. The page polls dub.get, so a reload picks it back up."""
import io
import itertools
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
from collections import Counter
from pathlib import Path

import numpy as np

from . import analyze, changer, jobs, library, models, narrate, stt, tts
from .rpc import RpcError, register

R44, R24 = analyze.R44, tts.RATE
MAX_S = analyze.MAX_S  # Analyze & Clone's limit
MIN_LINE_S, MERGE_GAP_S = 1.0, 0.5  # a shorter piece joins its speaker's neighbour this close: fragments read badly
WORD_TAIL_S = 0.25  # a word's speaker is read from its end: Whisper starts a word early, in the pause before it
MAX_LINE_S = 12.0  # a translated line stays inside one Chatterbox take (300 English letters, about 14 s)
REF_MIN_S = 5.0  # the shortest fallback reference: Chatterbox hears its first 6 s (T3) and 10 s (S3Gen)
GAP_S = 0.05  # silence between two placed lines
MAX_SPEEDUP = 1.25  # the spec's limit: a line that still doesn't fit is flagged, never truncated
OVER_MIN_S = 0.05  # a shorter overrun isn't flagged: nobody hears it (nor does the page show lateness under it)
LEAD_S = 0.3  # how early a line may start, into the silence before it
DUCK_DB, DUCK_RAMP_S = 4, 0.15  # the background under a placed line: masks what Kim left of the original voice
BLOCK_S = 30  # the mix reads and writes the stereo files this many seconds at a time
MAX_RESTARTS = 2  # automatic resumes at engine start since the job's last finished stage
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
CONSENT_TEXT = "I have the right to re-voice the people in this file."
LETTERS_PER_S = 20.9  # Chatterbox's speaking rate in English letters (M3: 294 letters in 14.1 s), for the "long" flag
MAX_TRANSLATION = 1000  # characters the page may type into one line
MAX_NAME = 40
EXPRESSIVENESS = 0.5  # Narrate's default, not shown
_SENTENCE_END = re.compile(r"[.!?…。！？؟।][\"'”’»」』)\]）]*$")
_VIDEO = re.compile(r"Stream #0:\d+[^:]*: Video: (\w+)")
_perth = None  # the watermarker, made on first use


def _cancelled():
    return RpcError("cancelled", "Dub cancelled.")


# --- lines --------------------------------------------------------------------------------------------------------

def lines_from(segments, turns):
    """The transcript as lines of one speaker each: a word goes to the speaker whose turns overlap its end (its last
    WORD_TAIL_S; all of a segment without word times) most, a segment is split where its words change speaker, a
    piece under MIN_LINE_S joins its speaker's neighbour, and one over MAX_LINE_S is split at a sentence end near its
    middle. A line starts where Whisper starts its first word. [{"n", "start", "end", "speaker", "text"}], n = 1.. in
    time order."""
    pieces = []
    for s in segments:
        # without word times a segment is one word, judged on all of it; transcript.clean stripped its text of the
        # space a word starts with
        words = s.get("words") or [{"start": s["start"], "end": s["end"], "word": " " + s["text"]}]
        tail = WORD_TAIL_S if s.get("words") else math.inf
        pieces += [(k, list(run)) for k, run in itertools.groupby(words, key=lambda w: _speaker(w, turns, tail))]
    lines = []
    for k, words in _join_short(pieces):
        for part in _split(words):
            lines.append({"n": len(lines) + 1, "start": part[0]["start"], "end": part[-1]["end"], "speaker": k,
                          "text": "".join(w["word"] for w in part).strip()})
    return lines


def _speaker(word, turns, tail=WORD_TAIL_S):
    """Whose turns overlap the word's last `tail` seconds most; with none, the speaker of the turn nearest its middle."""
    k = analyze._owner(max(word["start"], word["end"] - tail), word["end"], turns)
    if k is None:
        mid = (word["start"] + word["end"]) / 2
        k = min(turns, key=lambda t: max(t[0] - mid, mid - t[1], 0))[2]
    return k


def _join_short(pieces):
    """A (speaker, words) piece under MIN_LINE_S joins the piece next to it when that is the same speaker's, at most
    MERGE_GAP_S away, and the two span at most MAX_LINE_S; the earlier neighbour is tried first."""
    def joins(a, b):  # b right after a
        return (a[0] == b[0] and b[1][0]["start"] - a[1][-1]["end"] <= MERGE_GAP_S
                and b[1][-1]["end"] - a[1][0]["start"] <= MAX_LINE_S)
    out = []
    for i, p in enumerate(pieces):
        if p[1][-1]["end"] - p[1][0]["start"] < MIN_LINE_S:
            if out and joins(out[-1], p):
                out[-1] = (p[0], out[-1][1] + p[1])
                continue
            if i + 1 < len(pieces) and joins(p, pieces[i + 1]):
                pieces[i + 1] = (p[0], p[1] + pieces[i + 1][1])  # the loop reaches it next
                continue
        out.append(p)
    return out


def _split(words):
    """One piece's words as pieces of at most MAX_LINE_S: cut after the sentence-ending word nearest the middle, else
    at the largest pause between words (the one nearest the middle among equals: words often touch), until each
    fits. A single word is never cut."""
    if len(words) == 1 or words[-1]["end"] - words[0]["start"] <= MAX_LINE_S:
        return [words]
    mid, cuts = (words[0]["start"] + words[-1]["end"]) / 2, range(len(words) - 1)  # cut j: after word j
    ends = [j for j in cuts if _SENTENCE_END.search(words[j]["word"].strip())]
    j = (min(ends, key=lambda j: abs(words[j]["end"] - mid)) if ends else
         max(cuts, key=lambda j: (round(words[j + 1]["start"] - words[j]["end"], 3), -abs(words[j]["end"] - mid))))
    return _split(words[:j + 1]) + _split(words[j + 1:])


def _turns(stored, segments):
    """turns.json's turns and talk, talk keyed by int again (JSON made the keys strings; analyze._score compares them
    with the turns' int speakers). With no turns, everyone is speaker 1 and the turns are the segments' spans."""
    if stored.get("turns"):
        return stored["turns"], {int(k): v for k, v in stored["talk"].items()}
    return [[s["start"], s["end"], 1] for s in segments], {1: sum(s["end"] - s["start"] for s in segments)}


# --- timing -------------------------------------------------------------------------------------------------------

def _place(starts, lengths, total):
    """Where each take (lengths[i] seconds, line i starting at starts[i], in time order) plays, and how fast, in a
    file of `total` seconds: [{"at", "rate", "fit", "over_s", "late_s"}]. A line may run up to GAP_S before the next
    line's start; it (1) fits as it is, else (2) is sped up to at most MAX_SPEEDUP, else (3) also starts up to LEAD_S
    early, else (4) starts as early as it may at MAX_SPEEDUP and pushes the next lines later: "over" when its own
    speech is OVER_MIN_S or more too long (over_s: what it must lose), "late" when only a line before pushed it or
    it runs over by less. Voices never overlap and nothing is cut: a last line may run past `total`."""
    out, prev_end = [], -math.inf
    for i, (start, length) in enumerate(zip(starts, lengths)):
        begin = max(start, prev_end + GAP_S)
        limit = starts[i + 1] - GAP_S if i + 1 < len(starts) else total
        early = max(start - LEAD_S, prev_end + GAP_S, 0)
        over = max(0.0, length / MAX_SPEEDUP - (limit - max(start - LEAD_S, 0)))
        if length <= limit - begin:
            at, rate, fit = begin, 1.0, "fit"
        elif length / MAX_SPEEDUP <= limit - begin:
            at, rate, fit = begin, length / (limit - begin), "stretched"
        elif length / MAX_SPEEDUP <= limit - early:
            at, rate, fit = limit - length / MAX_SPEEDUP, MAX_SPEEDUP, "early"
        else:
            at, rate, fit = early, MAX_SPEEDUP, "over" if over >= OVER_MIN_S else "late"
        prev_end = at + length / rate
        out.append({"at": at, "rate": rate, "fit": fit, "over_s": over, "late_s": max(0.0, at - start)})
    return out


def _trim(y, rate):
    """A take without its leading and trailing 10 ms frames under -50 dBFS RMS, keeping 20 ms around the rest; an
    all-quiet take comes back empty."""
    n = rate // 100
    loud = np.flatnonzero(analyze._frame_db(np.pad(y, (0, -len(y) % n)), n) >= -50)
    if not len(loud):
        return y[:0]
    return y[max(0, loud[0] * n - rate // 50):(loud[-1] + 1) * n + rate // 50]


def _stretch(y, rate, factor, cancelled):
    """y sped up `factor` times by ffmpeg's atempo, which keeps the pitch: exactly round(len(y) / factor) samples."""
    import soundfile as sf
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / "in.wav", Path(tmp) / "out.wav"
        sf.write(str(src), y, rate, subtype="FLOAT")
        analyze._ffmpeg([os.environ.get("VS_FFMPEG", "ffmpeg"), "-nostdin", "-v", "error", "-y", "-i", str(src),
                         "-af", f"atempo={factor:.4f}", "-c:a", "pcm_f32le", str(dst)], cancelled)
        out = sf.read(str(dst), dtype="float32")[0][:round(len(y) / factor)]
    return np.pad(out, (0, round(len(y) / factor) - len(out)))


def _mark(y, rate):
    """Perth's watermark again, on every take before the mix: marked once (at synthesis), a take under the
    background lost its mark, and stretching may weaken it too (check batch 2)."""
    global _perth
    if _perth is None:
        import perth
        _perth = perth.PerthImplicitWatermarker()
    return tts.mark(_perth, y, rate)


# --- mixing -------------------------------------------------------------------------------------------------------

def _duck(n, spans, rate):
    """The background's gain, n samples: 1.0, DUCK_DB lower inside each (start, end) span, with DUCK_RAMP_S linear
    ramps before and after it (where ramps overlap, the lower gain)."""
    g, low, r = np.ones(n, np.float32), np.float32(10 ** (-DUCK_DB / 20)), round(DUCK_RAMP_S * rate)
    down = np.linspace(1, low, r, endpoint=False, dtype=np.float32)
    for a, b in spans:
        lo, hi = max(0, a - r), min(n, b + r)
        np.minimum(g[lo:a], down[r - (a - lo):], out=g[lo:a])
        g[a:b] = low
        np.minimum(g[b:hi], down[::-1][:hi - b], out=g[b:hi])
    return g


def _loudness(path):
    """Integrated loudness (LUFS, BS.1770) of the file's first audio stream by ffmpeg's ebur128 filter, which streams:
    an hour's stereo mix is never in memory. -99.0 for silence."""
    cmd = [os.environ.get("VS_FFMPEG", "ffmpeg"), "-nostdin", "-hide_banner", "-nostats", "-i",
           str(Path(path).resolve()), "-map", "0:a:0", "-af", "ebur128=framelog=quiet", "-f", "null", "-"]
    try:  # errors="replace": the report repeats the file's tags, which come from the user's file
        err = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=600).stderr
    except OSError as e:
        raise RpcError("ffmpeg_missing", "Voice Studio can't run ffmpeg.") from e
    found = re.findall(r"I:\s+(-?\d+(?:\.\d+)?) LUFS", err)
    return float(found[-1]) if found and float(found[-1]) > -70.0 else -99.0  # ffmpeg reads silence as -70


def _read(f, n):
    """The next n frames of an open sound file, zero-padded past its end."""
    p = f.read(n, dtype="float32", always_2d=True)
    return np.pad(p, ((0, n - len(p)), (0, 0)))


def _mix(folder, voices, spans, cancelled):
    """dub.wav: the background (input.wav - vocals.wav, per channel), DUCK_DB lower under the placed lines' spans,
    plus `voices` (mono, R44) at the original voices' loudness on every channel, levelled to the input's loudness
    with its peak at -1 dBFS at most (gain only). The stereo files are streamed BLOCK_S at a time: only `voices`,
    the duck envelope and one block are in memory."""
    import soundfile as sf
    block, part, mix, out = BLOCK_S * R44, folder / "voices.part.wav", folder / "mix.part.wav", folder / "dub.part.wav"
    sf.write(str(part), voices, R44, subtype="FLOAT")
    stem, own = _loudness(folder / "stem.wav"), _loudness(part)
    part.unlink()
    g_v = 1.0 if own <= -99 else 10 ** (((-23.0 if stem <= -99 else stem) - own) / 20)
    peak = 0.0
    with sf.SoundFile(str(folder / "input.wav")) as x, sf.SoundFile(str(folder / "vocals.wav")) as v:
        n = max(x.frames, len(voices))
        duck = _duck(n, spans, R44)
        with sf.SoundFile(str(mix), "w", R44, x.channels, "FLOAT") as m:
            for a in range(0, n, block):
                if cancelled():
                    raise _cancelled()
                k, said = min(block, n - a), voices[a:a + block]
                y = (_read(x, k) - _read(v, k)) * duck[a:a + k, None] + g_v * np.pad(said, (0, k - len(said)))[:, None]
                peak = max(peak, float(np.abs(y).max(initial=0)))
                m.write(y)
    del duck
    target, level = _loudness(folder / "input.wav"), _loudness(mix)
    g = 1.0 if level <= -99 else 10 ** (((-16.0 if target <= -99 else target) - level) / 20)
    g = min(g, 10 ** (-1 / 20) / peak) if peak else g
    with sf.SoundFile(str(mix)) as m, sf.SoundFile(str(out), "w", R44, m.channels, "PCM_16") as d:
        for y in m.blocks(block, dtype="float32", always_2d=True):
            if cancelled():
                raise _cancelled()
            d.write(np.clip(y * g, -1, 1))
    os.replace(out, folder / "dub.wav")
    mix.unlink()


# --- video --------------------------------------------------------------------------------------------------------

def _video_codec(stderr):
    """The codec of the first video stream in ffmpeg's report on a file, or None: cover art in an MP3 or M4A is not
    video."""
    for line in stderr.splitlines():
        m = _VIDEO.search(line)
        if m and "(attached pic)" not in line:
            return m.group(1)
    return None


def _video_args(codec):
    """h264 and hevc are copied (both play in Safari and Chrome; Safari needs hevc tagged hvc1); the rest re-encoded."""
    return {"h264": ["-c:v", "copy"], "hevc": ["-c:v", "copy", "-tag:v", "hvc1"]}.get(codec, X264)


def _mux(folder, codec, cancelled):
    """dub.mp4: source's video with dub.wav as AAC, labelled AI-generated. No -shortest: an overrun at the end keeps
    its audio. A copy ffmpeg refuses is re-encoded once."""
    part, tries = folder / "dub.part.mp4", [_video_args(codec)]
    if tries[0] != X264:
        tries.append(X264)
    for args in tries:
        cmd = [os.environ.get("VS_FFMPEG", "ffmpeg"), "-nostdin", "-v", "error", "-y",
               "-i", str((folder / "source").resolve()), "-i", str((folder / "dub.wav").resolve()),
               "-map", "0:V:0", "-map", "1:a:0", *args, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
               "-metadata", f"comment={narrate.LABEL}", str(part.resolve())]
        if analyze._ffmpeg(cmd, cancelled) == 0:
            os.replace(part, folder / "dub.mp4")
            return
    raise RpcError("mux_failed", "Voice Studio couldn’t write the video.")


# --- the job ------------------------------------------------------------------------------------------------------

_run = threading.Lock()  # one dub at a time
_lines_lock = threading.Lock()  # lines.json: each change is read, changed and written whole
_jobs = jobs.Jobs("dubs", "job.json", "dub", not_found="No such dub.",
                  interrupted="Voice Studio was closed while this dub ran. Resume it to go on.",
                  lost=("*.part.*",), busy="This dub is still running.",
                  # looked up when called; a stage that failed or was cancelled held its model until the except ended
                  after=lambda: analyze._free_mlx())
new_folder, trash_old = _jobs.new_folder, _jobs.trash_old


def _listed(names):
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def missing(target):
    """Names of the models a dub into `target` needs that aren't installed."""
    need = dict.fromkeys([*analyze.MODELS, models.TRANSLATOR, *tts.required_models(target)])
    return [models.MANIFEST[m].name for m in need if not models._installed(m)]


def _same_language(target):
    return RpcError("same_language", f"This file is already in {tts.LANGUAGES[target]}. Choose another language.")


def _bad_language(code):
    return RpcError("bad_language", f"Unknown language: {code!r}")


def check(target, spoken, review, consent):
    """The upload's query, checked before a byte of the file is read: (target, spoken language or None, review)."""
    from mlx_whisper.tokenizer import LANGUAGES as WHISPER
    if consent != "1":
        raise RpcError("consent_required", "Confirm you have the right to re-voice the people in this file.")
    if target not in tts.LANGUAGES:
        raise _bad_language(target)
    if spoken and spoken not in WHISPER:
        raise _bad_language(spoken)
    if spoken == target:
        raise _same_language(target)
    if review not in ("1", "0"):
        raise RpcError("bad_params", "review must be 1 or 0.")
    names = missing(target)
    if names:
        raise RpcError("model_missing", f"Download {_listed(names)} in Models first.")
    return target, spoken or None, review == "1"


def start(folder, file_name, target, spoken, review):
    """Queues the dub of folder/upload (the file as uploaded) into `target`; returns its id."""
    name = "".join(c for c in str(file_name or "") if unicodedata.category(c)[0] != "C")[:200] or "upload"
    return _jobs.start(folder, {"id": folder.name, "created_at": jobs.now(), "file_name": name, "status": "queued",
                                "stage": "decode", "progress": 0.0, "waiting": None, "duration_s": None,
                                "video": None, "spoken": spoken, "language": None, "target": target,
                                "review": review, "reviewed": False, "speakers": None, "overruns": [],
                                "warnings": [], "restarts": 0,
                                "consent": {"text": CONSENT_TEXT, "date": jobs.now()}}, _work)


def resume_interrupted():
    """At server start, by an engine alone on its folders: the dubs it stopped go on (MAX_RESTARTS each)."""
    return _jobs.resume_interrupted(_work, MAX_RESTARTS)


def _work(folder, cancel):
    if not _run.acquire(blocking=False):
        _jobs.update(folder, waiting="Waiting for another dub to finish")
        while not _run.acquire(timeout=0.25):
            if cancel.is_set():
                raise _cancelled()
    try:
        if cancel.is_set():
            raise _cancelled()
        _jobs.update(folder, status="running", waiting=None)
        with analyze._no_cache():  # freed buffers go back to the system
            _jobs.run_stages(folder, STAGES, cancel.is_set, _cancelled)
    finally:
        _run.release()


def _alone(folder, cancelled):
    """A stage's model runs with no other model in memory (analyze._alone), named "Dub" to whoever waits."""
    return analyze._alone(cancelled, lambda message: _jobs.update(folder, waiting=message), "another dub", "dub")


def _session():
    """The translator, in memory for the block. translate imports torch and transformers: only this stage does."""
    from . import translate
    return translate.session()


def _write_json(folder, name, value):
    part = folder / f"{name}.part.json"
    part.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(part, folder / f"{name}.json")


def _read_json(folder, name):
    return json.loads((folder / f"{name}.json").read_text("utf-8"))


def _change_lines(folder, changes):
    """lines.json with changes[n] (a dict of fields) applied to line n."""
    with _lines_lock:
        lines = _read_json(folder, "lines")
        for line in lines:
            line.update(changes.get(line["n"], {}))
        _write_json(folder, "lines", lines)


def _wanted(line, voices):
    """What a line's take must have been made from: its translation, spoken in its speaker's voice."""
    return {"text": (line.get("translation") or "").strip(), "voice": voices.get(line["speaker"])}


def _to_speak(lines, speakers):
    voices = {s["id"]: s["voice"] for s in speakers or []}
    return [line for line in lines if line.get("spoken") != _wanted(line, voices)]


def _translated(folder, state=None):
    try:
        return all(line.get("translation") is not None for line in _read_json(folder, "lines"))
    except FileNotFoundError:
        return False


# --- the stages ---------------------------------------------------------------------------------------------------

def _probe(src):
    """The codec of src's first video stream (not cover art), or None: ffmpeg's report on it (exit 1: no output)."""
    cmd = [os.environ.get("VS_FFMPEG", "ffmpeg"), "-nostdin", "-hide_banner", "-i", str(Path(src).resolve())]
    try:  # errors="replace": the report repeats the file's tags
        return _video_codec(subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=60).stderr)
    except OSError as e:
        raise RpcError("ffmpeg_missing", "Voice Studio can't run ffmpeg.") from e


def _decode(folder, state, progress, cancelled):
    src, video = folder / "source", state["video"]
    if (folder / "upload").exists():  # kept as source: a restart still has the file (upload isn't in `lost`)
        os.replace(folder / "upload", src)
    if not (folder / "input.wav").is_file():
        video = _probe(src)
        duration = analyze._decode(src, folder / "input.part.wav", cancelled, MAX_S, channels=2)
        _jobs.update(folder, duration_s=round(duration, 3), video=video)
        os.replace(folder / "input.part.wav", folder / "input.wav")
    if not video:  # only the mix of a video needs it
        src.unlink(missing_ok=True)


def _separate(folder, state, progress, cancelled):
    import soundfile as sf
    vocals = folder / "vocals.wav"
    if not vocals.is_file():
        with _alone(folder, cancelled):
            analyze._separate(folder / "input.wav", folder / "vocals.part.wav", progress, cancelled)
        os.replace(folder / "vocals.part.wav", vocals)
    part = folder / "stem.part.wav"
    with sf.SoundFile(str(vocals)) as v, sf.SoundFile(str(part), "w", R44, 1, "FLOAT") as stem:
        for block in v.blocks(60 * R44, dtype="float32", always_2d=True):
            stem.write(block.mean(1))
    os.replace(part, folder / "stem.wav")


def _speakers(folder, state, progress, cancelled):
    x16 = stt._decode(folder / "input.wav", cancelled)
    with _alone(folder, cancelled):
        turns, talk = analyze._speakers(analyze._diarize(x16))
    _write_json(folder, "turns", {"turns": [list(t) for t in turns], "talk": talk})


def _transcribe(folder, state, progress, cancelled):
    if (folder / "transcript.json").is_file():
        heard = _read_json(folder, "transcript")
    else:
        x16 = stt._decode(folder / "stem.wav", cancelled)
        with _alone(folder, cancelled):
            try:
                t = stt.transcribe(x16, state["spoken"] or "auto", lambda f, m: progress(f), cancelled, words=True)
            finally:
                analyze._free_whisper()
        heard = {"language": t["language"], "segments": t["segments"]}
        _write_json(folder, "transcript", heard)
    if not heard["segments"]:
        raise RpcError("no_speech", "No speech found in this file.")
    _jobs.update(folder, language=heard["language"])
    turns, _ = _turns(_read_json(folder, "turns"), heard["segments"])
    _write_json(folder, "lines", lines_from(heard["segments"], turns))
    if heard["language"] == state["target"]:  # the stage is done: dub.retarget goes on from the next one
        raise _same_language(state["target"])


def _reference(folder, card, language, cancelled):
    """ref-<k>.wav for speaker card `card`, made as analyze.pick makes pick.wav: the auto-pick, else the assembled
    units without Whisper's check if they last REF_MIN_S. Its seconds, or None: Studio Default."""
    import soundfile as sf
    spans = None
    if card["enough"]:  # else the auto-pick would spend its Whisper calls and fail
        try:
            spans = analyze._auto_pick(folder, card, language, cancelled)
        except RpcError as e:
            if e.code != "not_enough_speech":
                raise
    if spans is None:  # short sentences count here: nothing but their length failed them
        units = analyze.assemble([{**u, "passed": True} if u.get("only_short") else u for u in card["units"]])
        if analyze._length(units) < REF_MIN_S:
            return None
        spans = [(u["start"], u["end"]) for u in units]
    x = analyze._join([analyze._stem(folder, a, b) for a, b in spans])
    loudness = analyze._lufs(x, R44)
    x = np.clip(x * 10 ** ((-27 - loudness) / 20), -1, 1) if loudness > -90 else x
    part = folder / f"ref-{card['id']}.part.wav"
    sf.write(str(part), x, R44, subtype="PCM_16")
    os.replace(part, folder / f"ref-{card['id']}.wav")
    return round(len(x) / R44, 2)


def _voices(folder, state, progress, cancelled):
    segments, language = _read_json(folder, "transcript")["segments"], state["language"]
    turns, talk = _turns(_read_json(folder, "turns"), segments)
    owned = Counter(line["speaker"] for line in _read_json(folder, "lines"))
    stem16, mix16 = stt._decode(folder / "stem.wav", cancelled), stt._decode(folder / "input.wav", cancelled)
    speakers = []
    with _alone(folder, cancelled):
        cards = analyze._score(stem16, mix16, turns, talk, segments, {k: language for k in talk}, progress)
        del stem16, mix16
        for card in cards:
            if card["id"] in owned:  # a speaker with no line needs no voice
                seconds = _reference(folder, card, language, cancelled)
                speakers.append({"id": card["id"], "name": f"Speaker {card['id']}", "talk_s": card["talk_s"],
                                 "lines": owned[card["id"]], "reference_s": seconds,
                                 "voice": "own" if seconds else "default"})
    _jobs.update(folder, speakers=speakers)


def _bad(translation, text):
    return not translation or len(translation) > 4 * len(text) + 50


def _translate(folder, state, progress, cancelled):
    target = state["target"]
    if state["language"] == target:
        raise _same_language(target)
    lines = _read_json(folder, "lines")
    with _alone(folder, cancelled), _session() as tr:
        for i, line in enumerate(lines):
            if line.get("translation") is not None:
                continue
            progress(i / len(lines))
            out = tr(line["text"], target)  # alone: given its neighbours, the model sometimes translated them instead
            failed = _bad(out, line["text"])
            _change_lines(folder, {line["n"]: {"translation": "" if failed else out, "failed": failed}})


def _review(folder, state, progress, cancelled):
    if state["review"]:
        raise jobs.Paused("review")
    _jobs.update(folder, reviewed=True)


def _voice_path(folder, voice, k):
    """The reference speaker k's voice value names: None is Studio Default."""
    if voice == "default":
        return None
    if voice == "own" or voice.startswith("speaker:"):
        return folder / f"ref-{k if voice == 'own' else voice[8:]}.wav"
    try:
        return library.reference_path(voice)
    except RpcError:
        raise RpcError("not_found", "A voice chosen for a speaker is no longer in the library.") from None


def _speak(folder, state, progress, cancelled):
    import soundfile as sf
    voices = {s["id"]: s["voice"] for s in state["speakers"]}
    todo = _to_speak(_read_json(folder, "lines"), state["speakers"])
    for i, line in enumerate(todo):
        progress(i / len(todo))
        want, take = _wanted(line, voices), folder / f"line-{line['n']}.wav"
        skipped = "empty" if not want["text"] else None
        if not skipped:
            try:
                y = tts.synthesize(want["text"], state["target"], _voice_path(folder, want["voice"], line["speaker"]),
                                   EXPRESSIVENESS, cancelled, lambda m: _jobs.update(folder, waiting=m), me="dub")
            except RpcError as e:
                if e.code not in ("empty_text", "text_too_long"):
                    raise
                skipped = "unspeakable"
        if skipped:
            take.unlink(missing_ok=True)  # an earlier take of other text is never mixed
        else:
            part = folder / f"line-{line['n']}.part.wav"
            sf.write(str(part), np.clip(y, -1, 1), R24, subtype="PCM_16")
            os.replace(part, take)
        _change_lines(folder, {line["n"]: {"spoken": want, "skipped": skipped}})
    _jobs.update(folder, warnings=[f"Line {line['n']} couldn’t be spoken and was left out."
                                   for line in _read_json(folder, "lines") if line.get("skipped") == "unspeakable"])


def _mixdown(folder, state, progress, cancelled):
    import soundfile as sf
    from scipy.signal import resample_poly
    if not (folder / "dub.wav").is_file():
        lines = _read_json(folder, "lines")
        take = lambda line: _trim(sf.read(str(folder / f"line-{line['n']}.wav"), dtype="float32")[0], R24)
        # takes are read twice (lengths, then audio), so only one is in memory at a time
        taken = [(line, len(take(line))) for line in lines if (folder / f"line-{line['n']}.wav").is_file()]
        taken = [(line, n) for line, n in taken if n]  # an all-quiet take: its time goes to the line before
        placed = _place([line["start"] for line, _ in taken], [n / R24 for _, n in taken], state["duration_s"])
        voices = np.zeros(sf.info(str(folder / "input.wav")).frames, np.float32)
        spans, fits = [], {}
        for i, ((line, _), p) in enumerate(zip(taken, placed)):
            progress(i / len(taken))
            y = take(line)
            if p["rate"] > 1:
                y = _stretch(y, R24, p["rate"], cancelled)
            y = _mark(y, R24)
            y = resample_poly(y, 147, 80).astype(np.float32)  # 24 -> 44.1 kHz
            a = round(p["at"] * R44)
            if a + len(y) > len(voices):  # an overrun at the end: the dub runs longer than the file
                voices = np.pad(voices, (0, a + len(y) - len(voices)))
            voices[a:a + len(y)] += y
            spans.append((a, a + len(y)))
            fits[line["n"]] = {"fit": p["fit"], "rate": round(p["rate"], 3), "over_s": round(p["over_s"], 3),
                               "late_s": round(p["late_s"], 3)}
        blank = dict.fromkeys(("fit", "rate", "over_s", "late_s"))
        _change_lines(folder, {line["n"]: fits.get(line["n"], blank) for line in lines})
        _jobs.update(folder, overruns=[n for n, f in fits.items() if f["fit"] == "over"])
        _mix(folder, voices, spans, cancelled)
    if state["video"]:
        _mux(folder, state["video"], cancelled)


STAGES = (
    jobs.Stage("decode", 0.01, lambda f, s: (f / "input.wav").is_file() and (s["video"] or not (f / "source").exists()),
               _decode),
    jobs.Stage("separate", 0.15, lambda f, s: (f / "stem.wav").is_file(), _separate),
    jobs.Stage("speakers", 0.01, lambda f, s: (f / "turns.json").is_file(), _speakers),
    jobs.Stage("transcribe", 0.04, lambda f, s: (f / "lines.json").is_file(), _transcribe),
    jobs.Stage("voices", 0.04, lambda f, s: isinstance(s["speakers"], list), _voices),
    jobs.Stage("translate", 0.37, _translated, _translate),
    jobs.Stage("review", 0.0, lambda f, s: s["reviewed"], _review),
    jobs.Stage("speak", 0.36, lambda f, s: not _to_speak(_read_json(f, "lines"), s["speakers"]), _speak),
    jobs.Stage("mix", 0.02, lambda f, s: (f / "dub.wav").is_file() and (not s["video"] or (f / "dub.mp4").is_file()),
               _mixdown),
)


# --- the rest of the API ------------------------------------------------------------------------------------------

def _stopped(params):
    """(folder, state) of a dub whose thread isn't running; busy otherwise."""
    folder, state = _jobs.find(params.get("id"))
    if state["status"] in ("queued", "running"):
        raise RpcError("busy", _jobs.busy)
    return folder, state


def _restart(folder, **changes):
    """Runs a stopped dub again from its first stage not done, its automatic restarts counted from 0."""
    _jobs.update(folder, restarts=0, **changes)
    _jobs.resume(folder, _work)


def _not_ready(what="translation"):
    return RpcError("not_ready", f"The {what} hasn't finished.")


@register("dub.get")
def get(params, emit):
    folder, state = _jobs.find(params.get("id"))
    stale = state["status"] == "done" and bool(_to_speak(_read_json(folder, "lines"), state["speakers"]))
    return {**state, "stale": stale}


@register("dub.lines")
def get_lines(params, emit):
    folder, state = _jobs.find(params.get("id"))
    if not (folder / "lines.json").is_file():
        raise _not_ready("transcription")
    lines, voices = _read_json(folder, "lines"), {s["id"]: s["voice"] for s in state["speakers"] or []}
    out = []
    for i, line in enumerate(lines):
        tr = line.get("translation")
        room = (lines[i + 1]["start"] - GAP_S if i + 1 < len(lines) else state["duration_s"]) - line["start"]
        est = None if tr is None else tts._size(tr) / LETTERS_PER_S
        current = line.get("spoken") == _wanted(line, voices)
        mixed = current and line.get("fit") is not None  # the fit is of the take the line has now
        flag = ("empty" if line.get("failed") or (tr is not None and not tr.strip()) else
                "over" if mixed and line["fit"] == "over" else
                "long" if not mixed and est is not None and est > (room + LEAD_S) * MAX_SPEEDUP else None)
        out.append({**{k: line[k] for k in ("n", "start", "end", "speaker", "text")}, "translation": tr,
                    "failed": bool(line.get("failed")), "est_s": None if est is None else round(est, 2),
                    "room_s": round(room, 3), "flag": flag,
                    "spoken": current and (folder / f"line-{line['n']}.wav").is_file(),
                    "skipped": line.get("skipped"),
                    **{k: line.get(k) for k in ("fit", "rate", "over_s", "late_s")}})
    return out


def _check_voice(voice, k, speakers):
    """A speaker's voice value: their own (with a reference), Studio Default, another speaker's who has a
    reference, or a library voice."""
    has = lambda j: speakers.get(j, {}).get("reference_s") is not None
    other = re.fullmatch("speaker:([0-9]+)", voice) if isinstance(voice, str) else None
    if voice == "default" or (voice == "own" and has(k)) or (other and has(int(other[1]))):
        return
    if isinstance(voice, str) and library.UUID_RE.fullmatch(voice):
        library.reference_path(voice)  # not_found once deleted
        return
    raise RpcError("bad_params", "Choose their own voice, another speaker's, Studio Default or a library voice.")


@register("dub.edit")
def edit(params, emit):
    """Translations and speakers (name, voice) changed as typed, all or nothing; saved, not spoken (dub.speak)."""
    edits, renames = params.get("lines") or [], params.get("speakers") or []
    bad = RpcError("bad_params", "Send lines as [{n, translation}] and speakers as [{id, name?, voice?}].")
    if not (isinstance(edits, list) and isinstance(renames, list)):
        raise bad
    with _lines_lock:  # the job's state is read here too: two edits never lose one another's changes
        folder, state = _stopped(params)
        changes = {}
        if edits:
            if not _translated(folder):
                raise _not_ready()
            known = {line["n"] for line in _read_json(folder, "lines")}
            for e in edits:
                if not (isinstance(e, dict) and type(e.get("n")) is int and e["n"] in known
                        and isinstance(e.get("translation"), str)):
                    raise bad
                if len(e["translation"]) > MAX_TRANSLATION:
                    raise RpcError("text_too_long", f"Use a translation of {MAX_TRANSLATION} characters or fewer.")
                changes[e["n"]] = {"translation": e["translation"], "failed": False}
        if renames:
            if state["speakers"] is None:
                raise _not_ready("speaker search")
            speakers = {s["id"]: dict(s) for s in state["speakers"]}
            for e in renames:
                if not (isinstance(e, dict) and type(e.get("id")) is int and e["id"] in speakers):
                    raise bad
                if "name" in e:
                    if not isinstance(e["name"], str) or len(e["name"].strip()) > MAX_NAME:
                        raise RpcError("bad_params", f"Use a name of {MAX_NAME} characters or fewer.")
                    speakers[e["id"]]["name"] = e["name"].strip() or f"Speaker {e['id']}"
                if "voice" in e:
                    _check_voice(e["voice"], e["id"], speakers)
                    speakers[e["id"]]["voice"] = e["voice"]
            state = _jobs.update(folder, speakers=list(speakers.values()))
        if changes:
            lines = _read_json(folder, "lines")
            for line in lines:
                line.update(changes.get(line["n"], {}))
            _write_json(folder, "lines", lines)
    return {"stale": state["status"] == "done" and bool(_to_speak(_read_json(folder, "lines"), state["speakers"]))}


@register("dub.speak")
def speak(params, emit):
    """Speaks what changed since (or everything, after review) and mixes again."""
    folder, _ = _stopped(params)
    if not _translated(folder):
        raise _not_ready()
    for name in ("dub.wav", "dub.mp4"):
        (folder / name).unlink(missing_ok=True)
    _restart(folder, reviewed=True)
    return {}


@register("dub.retarget")
def retarget(params, emit):
    """Dubs into another language: the transcript, speakers and voices are kept; translation and speech start over."""
    folder, state = _stopped(params)
    if not (folder / "lines.json").is_file():
        raise _not_ready("transcription")
    target = params.get("target")
    if target not in tts.LANGUAGES:
        raise _bad_language(target)
    names = missing(target)
    if names:
        raise RpcError("model_missing", f"Download {_listed(names)} in Models first.")
    if target == state["language"]:
        raise _same_language(target)
    with _lines_lock:
        _write_json(folder, "lines", [{k: line[k] for k in ("n", "start", "end", "speaker", "text")}
                                      for line in _read_json(folder, "lines")])
    for path in [*folder.glob("line-*.wav"), folder / "dub.wav", folder / "dub.mp4"]:
        path.unlink(missing_ok=True)
    _restart(folder, target=target, reviewed=False, overruns=[], warnings=[])
    return {}


@register("dub.resume")
def resume(params, emit):
    folder, state = _stopped(params)
    if (state.get("error") or {}).get("code") in ("no_speech", "unreadable_audio", "too_long"):
        raise RpcError("cannot_resume", "This file can't be dubbed. Choose another file.")
    if not any((folder / name).exists() for name in ("input.wav", "upload", "source")):
        raise RpcError("cannot_resume", "Add the file again.")
    _restart(folder)
    return {}


@register("dub.cancel")
def cancel(params, emit):
    _jobs.cancel(params.get("id"))
    return {}


@register("dub.delete")
def delete(params, emit):
    _jobs.delete(params.get("id"))
    return {}


@register("dub.list")
def list_dubs(params, emit):
    return _jobs.list(("id", "created_at", "status", "file_name", "target"))


# --- files for the routes -----------------------------------------------------------------------------------------

def _file(did, name):
    path = _jobs.find(did)[0] / name
    if not path.is_file():
        raise RpcError("not_found", "That file isn't ready yet.")
    return path


def input_path(did):
    return _file(did, "input.wav")


def audio(did, start, end):
    """WAV bytes (16-bit, stereo) of the decoded file from start to end seconds (at most 30 s)."""
    import soundfile as sf
    folder, state = _jobs.find(did)
    try:
        start, end = float(start), float(end)
    except (TypeError, ValueError):
        raise RpcError("not_found", "No such range.") from None
    if not ((folder / "input.wav").is_file() and 0 <= start < end <= state["duration_s"] and end - start <= 30):
        raise RpcError("not_found", "No such range.")
    x = sf.read(str(folder / "input.wav"), start=round(start * R44), stop=round(end * R44), dtype="float32")[0]
    buf = io.BytesIO()
    sf.write(buf, np.clip(x, -1, 1), R44, format="WAV", subtype="PCM_16")  # a decoded file may peak over 1
    return buf.getvalue()


def ref_path(did, k):
    """ref-<k>.wav; `k` as the URL gives it."""
    if not re.fullmatch("[0-9]+", k):
        raise RpcError("not_found", "No such speaker.")
    return _file(did, f"ref-{k}.wav")


def line_path(did, n):
    """line-<n>.wav; `n` as the URL gives it."""
    if not re.fullmatch("[0-9]+", n):
        raise RpcError("not_found", "No such line.")
    return _file(did, f"line-{n}.wav")


def result_path(did):
    """(path, media type) of a finished dub: dub.mp4 for a video, else dub.wav."""
    folder, state = _jobs.find(did)
    path = folder / ("dub.mp4" if state["video"] else "dub.wav")
    if state["status"] != "done" or not path.is_file():
        raise RpcError("not_found", "The dub hasn't finished.")
    return path, "video/mp4" if state["video"] else "audio/wav"


def export(did, fmt):
    """(file, media type, file name, ASCII file name, folder to remove once sent or None) of a finished dub as
    `fmt`: mp4 is dub.mp4 itself (video jobs only); wav, mp3 and m4a are made from dub.wav, labelled AI-generated,
    into a new temporary folder. A file, not bytes: an hour's WAV is 635 MB."""
    if fmt != "mp4" and fmt not in narrate.FORMATS:
        raise RpcError("bad_params", "Export as mp4, wav, mp3 or m4a.")
    folder, state = _jobs.find(did)
    if state["status"] != "done" or not (folder / "dub.wav").is_file():
        raise _not_ready("dub")
    names = changer._names(state["file_name"], tts.LANGUAGES[state["target"]], fmt)
    if fmt == "mp4":
        if not state["video"]:
            raise RpcError("bad_params", "Only a video dub exports as MP4.")
        return folder / "dub.mp4", "video/mp4", *names, None
    tmp = Path(tempfile.mkdtemp())
    out = tmp / f"dub.{fmt}"
    cmd = [os.environ.get("VS_FFMPEG", "ffmpeg"), "-nostdin", "-v", "error", "-i", str((folder / "dub.wav").resolve()),
           "-metadata", f"comment={narrate.LABEL}", *narrate.FORMATS[fmt][1], str(out)]
    try:
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=600)
        except OSError as e:
            raise RpcError("ffmpeg_missing", "Voice Studio can't run ffmpeg.") from e
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return out, narrate.FORMATS[fmt][0], *names, tmp


def subtitles(did, fmt):
    """(text, file name, ASCII file name) of the translated lines as `fmt` subtitles, at the original times."""
    if fmt not in ("srt", "vtt"):
        raise RpcError("bad_params", "Export subtitles as srt or vtt.")
    folder, state = _jobs.find(did)
    if not _translated(folder):
        raise _not_ready()
    segments = [{"start": line["start"], "end": line["end"], "text": line["translation"]}
                for line in _read_json(folder, "lines") if line["translation"].strip()]
    return (analyze.EXPORTS[fmt][1](segments),
            *changer._names(state["file_name"], tts.LANGUAGES[state["target"]], fmt))
