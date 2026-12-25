"""Voice Changer: a take (recorded or uploaded, up to 10 minutes) said again in another voice, with the same words,
timing and delivery, by Chatterbox's S3Gen: the MLX model Narrate loads. Measurements and decisions:
docs/plans/2026-12-23-voice-studio-m5-voice-changer.md.

A conversion = <VS_RENDERS_DIR>/conversions/<uuid>/ holding job.json, input.wav (the take, 44.1 kHz mono), stem.wav
(its voices, once background removal ran: another voice on the same take skips it) and, once done, out.wav (24 kHz).
It runs in a background thread that holds tts._lock for its model work, so Narrate and Analyze & Clone stages wait for
it and it for them. The page polls changer.get, so a reload picks the job back up."""
import os
import re
import shutil
import tempfile
import time
import unicodedata
from pathlib import Path

import numpy as np

from . import analyze, jobs, library, models, narrate, stt, tts
from .rpc import RpcError, register

MAX_S = 600
CHUNK_S = 15  # the most converted in one call: similarity falls with call length, and MLX stops at ~290 s
PAD_S = 0.2  # neighbouring audio converted on each side of a chunk, then dropped: keeps HiFT's 40 ms fade-in out
XFADE_S = 0.02  # linear crossfade centred on each cut: no click at a cut inside speech
PROMPT_LUFS = -27  # the reference's level: the output follows it, and stays off HiFT's 0.99 clamp
OUT_LUFS = -16
PEAK_DBFS = -1
MIN_SPEECH_S = 1.0
STEM_FLOOR_LUFS = -60  # Kim's stem of a take with no speech: street -72, pink -93 (quiet speech: -50)
GUARD_LUFS = -18  # hearing safety: converted speech lands at -26 to -29 LUFS; noise anywhere from -10 to -35
# CAM++ cosine to the voice of what S3Gen made: a sentence 0.27-0.87, a lone word on its own 0.16-0.46; noise up to
# 0.16 as a whole chunk, 0.23 as the sub-second blip in it the gate took for speech (measured 2026-12-24)
SIM_FLOOR = 0.2
R44, R24, R16, FRAME = analyze.R44, tts.RATE, stt.RATE, stt.FRAME
GRID = 640  # one speech token at 16 kHz: a chunk cut on it comes back exactly as long as it went in
REF_S = 10  # what S3Gen hears of a reference
MIN_PAUSE_S = 0.2
STAGES = ("decode", "clean", "convert")
STUDIO_DEFAULT = "Studio Default"
_jobs = jobs.Jobs("conversions", "job.json", "conversion", not_found="No such conversion.",
                  interrupted="Voice Studio was closed while this ran. Convert it again.",
                  lost=("upload", "input.tmp.wav", "stem.tmp.wav", "out.tmp.wav"),
                  busy="This conversion is still running.",
                  # looked up when called; a cancelled Kim held its weights until the except ended
                  after=lambda: analyze._free_mlx())
new_folder, trash_old = _jobs.new_folder, _jobs.trash_old


def missing(remove_noise):
    """Names of the models a conversion needs that aren't installed (Kim only to remove the background)."""
    need = [tts.MLX, tts.TOKENIZER, analyze.CAMPP] + [analyze.KIM] * bool(remove_noise)
    return [models.MANIFEST[m].name for m in need if not models._installed(m)]


def _check(voice_id, remove_noise, kim):
    """(voice id, voice name) of the target, Studio Default for None or "", once the models it needs are in."""
    if not isinstance(remove_noise, bool):
        raise RpcError("bad_params", "remove_noise must be true or false.")
    names = missing(kim)
    if names:
        raise RpcError("model_missing", f"Download {' and '.join(filter(None, [', '.join(names[:-1]), names[-1]]))} "
                                        f"in Models first.")
    if voice_id in (None, ""):
        return None, STUDIO_DEFAULT
    return voice_id, library._find(voice_id)[1]["name"]


def _reference(voice_id):
    return tts.STUDIO_DEFAULT if voice_id is None else library.voices_dir() / voice_id / "reference.wav"


def start(folder, file_name, voice_id, remove_noise):
    """Queues the conversion of folder/upload (the file as uploaded) into the voice `voice_id`; returns its id."""
    voice_id, voice_name = _check(voice_id, remove_noise, remove_noise)
    name = "".join(c for c in str(file_name or "") if unicodedata.category(c)[0] != "C")[:200] or "Recording"
    return _start(folder, {"id": folder.name, "created_at": jobs.now(), "file_name": name, "duration_s": None},
                  voice_id, voice_name, remove_noise)


def _start(folder, kept, voice_id, voice_name, remove_noise):
    take, stem = (folder / "input.wav").is_file(), (folder / "stem.wav").is_file()
    job = {**kept, "status": "queued", "progress": 0.0, "waiting": None,
           "stage": "convert" if take and (stem or not remove_noise) else "clean" if take else "decode",
           "voice_id": voice_id, "voice_name": voice_name, "remove_noise": remove_noise, "muted": [], "warnings": []}
    return _jobs.start(folder, job, lambda f, cancel: _convert(f, cancel, job))


def _cancelled():
    return RpcError("cancelled", "Conversion cancelled.")


def _no_speech(remove_noise):
    return RpcError("no_speech", "No speech found in this recording." +
                    ("" if remove_noise else " Try turning on Remove background noise."))


def _turn(cancelled, waiting):
    """tts._lock (the model's: one model job at a time) for the block, as tts.turn waits for it."""
    return tts.turn("conversion", cancelled, waiting, _cancelled)


# --- the pipeline ---------------------------------------------------------------------------------------------

def _convert(folder, cancel, job):
    import soundfile as sf
    cancelled = cancel.is_set
    take, stem = folder / "input.wav", folder / "stem.wav"
    decoding, cleaning = not take.is_file(), job["remove_noise"] and not stem.is_file()
    share = {"decode": 0.02 * decoding, "clean": 0.49 * cleaning}  # Kim takes about as long as the conversion
    share["convert"] = 1 - sum(share.values())
    last = [0.0]

    def progress(stage, fraction):
        if cancelled():
            raise _cancelled()
        now = time.monotonic()
        if fraction in (0, 1) or now - last[0] >= 0.5:  # job.json at most twice a second
            last[0] = now
            done = sum(share[s] for s in STAGES[:STAGES.index(stage)])
            _jobs.update(folder, stage=stage, progress=round(min(1.0, done + share[stage] * fraction), 4))

    (folder / "out.wav").unlink(missing_ok=True)  # another voice replaces the last result
    _jobs.update(folder, status="running")
    if decoding:
        progress("decode", 0)
        duration = analyze._decode(folder / "upload", folder / "input.tmp.wav", cancelled, MAX_S)
        os.replace(folder / "input.tmp.wav", take)
        (folder / "upload").unlink()
        _jobs.update(folder, duration_s=round(duration, 3))
    reference = _reference(job["voice_id"])
    with _turn(cancelled, lambda message: _jobs.update(folder, waiting=message)), analyze._no_cache():
        if cleaning:
            progress("clean", 0)
            # drops Kim's function object, then frees MLX: only both give its memory back before converting
            analyze._separate(take, folder / "stem.tmp.wav", lambda f: progress("clean", f), cancelled)
            os.replace(folder / "stem.tmp.wav", stem)
        progress("convert", 0)
        x16 = _to16(sf.read(str(stem if job["remove_noise"] else take), dtype="float32")[0])
        loudness = analyze._lufs(x16, R16)
        # levelled first: the gate's floor is absolute, and a quiet take reads as silent otherwise
        speech, level = stt._speech((x16 * 10 ** ((-23 - loudness) / 20) if loudness > -90 else x16).astype(np.float32))
        if _refuse(speech.sum() * FRAME / R16, loudness, job["remove_noise"]):
            raise _no_speech(job["remove_noise"])
        cuts = _plan(speech, level, len(x16))
        pad, outs, muted, heard = round(PAD_S * R16 / GRID) * GRID, [], [], 0
        near = np.convolve(speech, np.ones(2 * round(PAD_S * R16 / FRAME) + 1), "same") > 0  # speech, padded by PAD_S
        convert, unlike = _converter(reference), _unlike(reference)
        for k, (c0, c1) in enumerate(zip(cuts, cuts[1:])):
            progress("convert", k / (len(cuts) - 1))
            if not reference.is_file():  # the voice was deleted while this ran
                raise tts._gone()
            a = max(0, c0 - pad)
            y = convert(x16[a:c1 + pad])
            kept = y[(c0 - a) * R24 // R16:(c1 - a) * R24 // R16]
            said, loud = kept[_frames(len(kept), speech, c0)], _too_loud(kept)
            if not (loud or unlike(kept)):  # judged whole first: speech the gate hears in scraps sounds like no one
                heard += len(said)
            elif not loud and len(said) and not unlike(said):  # a lone word in the quiet around it, or a blip of noise
                y, heard = y * _frames(len(y), near, a), heard + len(said)  # so keep only that, and a margin
            else:
                y = np.zeros_like(y)
                if len(said):  # where the gate heard nothing said, muting loses nothing: no warning for it
                    muted.append([round(c0 / R16, 3), round(c1 / R16, 3)])
            outs.append(y)
        del convert, unlike
        if heard < MIN_SPEECH_S * R24:  # less speech left in the voice than a take may have: noise that got through
            raise _no_speech(job["remove_noise"])
        outs = [_mark(y) for y in outs]  # chunk by chunk: Perth over a whole 10-minute take held about 3 GB more
        y = _level(_join(outs, cuts, pad, len(x16) * R24 // R16))  # marked first: the mark moves the peak
    tmp = folder / "out.tmp.wav"
    sf.write(str(tmp), np.clip(y, -1, 1), R24, subtype="PCM_16")
    os.replace(tmp, folder / "out.wav")  # a player never reads half a file
    _jobs.update(folder, status="done", stage="convert", progress=1.0, muted=muted,
                 warnings=["Parts of this recording came out as noise and were muted."] if muted else [])


def _to16(x44):
    from mlx_audio.utils import resample_audio  # the tokenizer's own resampler: band-limited below 8 kHz
    return np.asarray(resample_audio(x44, R44, R16), np.float32)


def _refuse(speech_s, loudness, remove_noise):
    """Whether a take reads as having no speech: under MIN_SPEECH_S of it, or, as Kim's stem, quieter than
    STEM_FLOOR_LUFS (once levelled, the gate hears some street noise as speech; its stem stays far quieter)."""
    return speech_s < MIN_SPEECH_S or (remove_noise and loudness < STEM_FLOOR_LUFS)


def _plan(speech, level, n):
    """Where to cut a take of n samples (16 kHz) into chunks of at most CHUNK_S: [0, cuts..., n], every cut on the
    token grid. A cut goes in the latest pause (a non-speech run >= MIN_PAUSE_S) whose middle is past half a chunk, at
    the frame nearest that middle among those within 3 dB of the pause's quietest; with no pause, at the window's
    quietest frame. Once 2 chunks or less are left, the cut aims at the middle of what is left: no tiny last chunk.
    speech, level: per FRAME, as stt._speech gives them."""
    size = CHUNK_S * R16
    pauses, a = [], None  # [first, end) frames of each non-speech run
    for i, v in enumerate(np.append(speech, True)):
        if not v and a is None:
            a = i
        elif v and a is not None:
            if (i - a) * FRAME >= MIN_PAUSE_S * R16:
                pauses.append((a, i))
            a = None
    cuts = [0]
    while (left := n - cuts[-1]) > size:
        s = cuts[-1]
        if left > 2 * size:
            lo, hi, aim = s + size // 2, s + size, None
        else:  # both chunks at most `size`
            lo, hi, aim = s + max(left // 4, left - size), s + min(3 * left // 4, size), s + left // 2
        mids = [((p0 + p1) * FRAME // 2, p0, p1) for p0, p1 in pauses if lo < (p0 + p1) * FRAME // 2 <= hi]
        f0, f1 = -(-lo // FRAME), min(hi // FRAME, len(level))
        if mids:
            _, p0, p1 = mids[-1] if aim is None else min(mids, key=lambda m: abs(m[0] - aim))
            quiet = np.flatnonzero(level[p0:p1] <= level[p0:p1].min() + 3)
            c = (p0 + int(quiet[np.argmin(np.abs(quiet - (p1 - p0 - 1) / 2))])) * FRAME + FRAME // 2
        elif f0 < f1:
            c = (f1 - 1 - int(np.argmin(level[f0:f1][::-1]))) * FRAME + FRAME // 2  # the latest, if tied
        else:
            c = (lo + hi) // 2
        cuts.append(min(max(round(c / GRID) * GRID, -(-lo // GRID) * GRID), hi // GRID * GRID))
    return cuts + [n]


def _converter(reference):
    """convert(x16) -> those words in the voice of `reference` (24 kHz; 1.5 samples per input sample, rounded up to a
    whole token): S3Gen of the loaded MLX Chatterbox, on the reference's first REF_S seconds levelled to PROMPT_LUFS
    in memory (the stored file is untouched), embedded once."""
    import mlx.core as mx
    from mlx_audio.tts.models.chatterbox.s3tokenizer import log_mel_spectrogram
    from mlx_audio.utils import resample_audio
    m = tts._backend("mlx").model

    def tokens(x16):
        mel = log_mel_spectrogram(x16)[None]
        return m._s3_tokenizer(mel, mx.array([mel.shape[2]]))

    ref24 = _voice(reference, R24)
    loudness = analyze._lufs(ref24, R24)
    ref24 = mx.array(np.clip(ref24 * 10 ** ((PROMPT_LUFS - loudness) / 20), -1, 1) if loudness > -90 else ref24)
    ref = m.s3gen.embed_ref(ref24[None], R24, *tokens(resample_audio(ref24, R24, R16)))
    mx.eval(*ref.values())

    def convert(x16):
        wav, _ = m.s3gen.inference(tokens(mx.array(x16))[0], ref, finalize=True)
        return np.array(wav[0], np.float32)
    return convert


def _voice(reference, rate):
    """The first REF_S seconds of `reference` at `rate`: what S3Gen hears of it."""
    from mlx_audio.utils import load_audio
    try:
        return np.array(load_audio(str(reference), sample_rate=rate), np.float32)[:REF_S * rate]
    except Exception:
        if reference.is_file():
            raise
        raise tts._gone() from None  # deleted while the model loaded


def _frames(n, speech, start):
    """`speech` (per FRAME of the 16 kHz take) for each of n samples at 24 kHz from sample `start` of the take; past its
    last frame, that frame's."""
    return speech[np.minimum((start + np.arange(n) * R16 // R24) // FRAME, len(speech) - 1)]


def _unlike(reference):
    """unlike(y) -> whether converted audio (24 kHz) sounds unlike the voice of `reference`: what S3Gen makes of noise
    the gate took for speech, which can come out as quiet as speech does. Too short to embed isn't judged."""
    from mlx_audio.utils import resample_audio
    embed = analyze._embedder()
    voice = embed(_voice(reference, R16))

    def unlike(y):
        e = embed(np.asarray(resample_audio(y, R24, R16), np.float32))
        return bool(e.any() and voice.any()) and float(e @ voice) < SIM_FLOOR
    return unlike


def _too_loud(kept):
    """Hearing safety: a chunk that came out louder than converted speech does is loud noise the converter made of a
    take with no speech in it."""
    return analyze._lufs(kept, R24) > GUARD_LUFS


def _join(outs, cuts, pad, n24):
    """The chunks' outputs (chunk k converted from max(0, cuts[k] - pad) at 16 kHz) as one take of n24 samples at
    24 kHz: each kept between its cuts, joined by XFADE_S linear crossfades centred on the cuts."""
    out, h = np.zeros(n24, np.float32), round(XFADE_S * R24 / 2)
    ramp = np.linspace(0, 1, 2 * h + 2, dtype=np.float32)[1:-1]
    last = len(outs) - 1
    for k, y in enumerate(outs):
        a = max(0, cuts[k] - pad) * R24 // R16
        lo, hi = cuts[k] * R24 // R16 - h if k else 0, cuts[k + 1] * R24 // R16 + h if k < last else n24
        w = np.ones(hi - lo, np.float32)
        if k:
            w[:2 * h] = ramp
        if k < last:
            w[-2 * h:] = ramp[::-1]
        seg = y[lo - a:hi - a]
        out[lo:hi] += w * np.pad(seg, (0, hi - lo - len(seg)))  # an output short of its input reads as silence
    return out


def _level(y, rate=R24):
    """y at OUT_LUFS, or quieter if that would take its peak over PEAK_DBFS: gain only, no limiter."""
    loudness, peak = analyze._lufs(y, rate), float(np.abs(y).max(initial=0))
    gain = 10 ** ((OUT_LUFS - loudness) / 20) if loudness > -90 else 1.0
    if peak * gain > 10 ** (PEAK_DBFS / 20):
        gain = 10 ** (PEAK_DBFS / 20) / peak
    return (y * gain).astype(np.float32)


def _mark(y):
    """Perth's watermark, as every Narrate take carries it."""
    return tts.mark(tts._backend("mlx").watermarker, y, R24)


# --- the rest of the API ------------------------------------------------------------------------------------------

@register("changer.convert")
def convert(params, emit):
    """Converts the stored take again, into another voice (reusing stem.wav when removal is on)."""
    folder, job = _jobs.find(params.get("id"))
    if job["status"] in ("queued", "running"):
        raise RpcError("busy", _jobs.busy)
    remove_noise = params.get("remove_noise", True)
    voice_id, voice_name = _check(params.get("voice_id"), remove_noise,
                                  remove_noise is True and not (folder / "stem.wav").is_file())
    if not (folder / "input.wav").is_file():  # it never decoded
        raise RpcError("not_found", "This conversion has no recording to convert. Add the file again.")
    _start(folder, {k: job[k] for k in ("id", "created_at", "file_name", "duration_s")}, voice_id, voice_name,
           remove_noise)
    return {}


@register("changer.get")
def get(params, emit):
    return _jobs.find(params.get("id"))[1]


@register("changer.list")
def list_conversions(params, emit):
    return _jobs.list(("id", "created_at", "status", "file_name", "voice_name"))


@register("changer.cancel")
def cancel(params, emit):
    _jobs.cancel(params.get("id"))
    return {}


@register("changer.delete")
def delete(params, emit):
    _jobs.delete(params.get("id"))
    return {}


def input_path(cid):
    path = _jobs.find(cid)[0] / "input.wav"
    if not path.is_file():
        raise RpcError("not_found", "The recording isn't ready yet.")
    return path


def out_path(cid):
    folder, job = _jobs.find(cid)
    if job["status"] != "done" or not (folder / "out.wav").is_file():
        raise RpcError("not_found", "The conversion hasn't finished.")
    return folder / "out.wav"


def _names(file_name, voice_name, ext):
    """The export's file names: "<take> – <voice>.<ext>", and an ASCII fallback. No quotes, path separators or
    control characters: they could end the header, or the file name, early."""
    def clean(text, limit):
        text = "".join(" " if unicodedata.category(c)[0] == "C" else c for c in text if c not in "\"'/\\:")
        text = " ".join(text.split())[:limit].strip(" .")
        return text, " ".join(re.sub(r"[^A-Za-z0-9 _-]", "", unicodedata.normalize("NFKD", text)).split())
    (take, take_plain), (voice, voice_plain) = clean(Path(file_name).stem, 60), clean(voice_name, 40)
    return (f"{take or 'Recording'} – {voice or 'voice'}.{ext}",
            f"{take_plain or 'Recording'} - {voice_plain or 'voice'}.{ext}")


def export(cid, fmt):
    """(bytes, file name, ASCII file name) of a finished conversion as `fmt`, labelled AI-generated."""
    if fmt not in narrate.FORMATS:
        raise RpcError("bad_params", "Export as wav, mp3 or m4a.")
    folder, job = _jobs.find(cid)
    not_ready = RpcError("not_ready", "The conversion hasn't finished.")
    if job["status"] != "done":
        raise not_ready
    with tempfile.TemporaryDirectory() as tmp:
        try:  # a copy: another voice may replace out.wav while ffmpeg reads it
            shutil.copyfile(folder / "out.wav", Path(tmp) / "take.wav")
        except FileNotFoundError:
            raise not_ready from None
        return narrate.encode(Path(tmp) / "take.wav", fmt), *_names(job["file_name"], job["voice_name"], fmt)
