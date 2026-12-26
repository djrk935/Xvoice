"""Voice Library. A voice = <VS_VOICES_DIR>/<uuid>/ holding voice.json + reference.wav."""
import json
import os
import re
import shutil
import subprocess
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .rpc import RpcError, register

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# ISO 639-1, and "jw": Whisper's code for Javanese (ISO's "jv"), which Analyze & Clone offers as the language it heard
ISO_639_1 = set("""aa ab ae af ak am an ar as av ay az ba be bg bi bm bn bo br bs ca ce ch co cr cs cu cv cy da de dv dz
ee el en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy hz ia id ie ig ii ik io is it iu ja
jv jw ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb lg li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne
ng nl nn no nr nv ny oc oj om or os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss st su sv
sw ta te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi yo za zh zu""".split())


def voices_dir():
    return Path(os.environ["VS_VOICES_DIR"])


def _load(folder):
    """The voice in `folder`, or None if anything about it is damaged."""
    try:
        v = json.loads((folder / "voice.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # RecursionError: json's answer to a file nested thousands deep
        return None
    ok = (isinstance(v, dict) and v.get("id") == folder.name and isinstance(v.get("name"), str)
          and isinstance(v.get("created_at"), str) and (folder / "reference.wav").is_file())
    return v if ok else None


def _find(voice_id):
    # canonical-UUID check first: blocks "../x" and, on case-insensitive APFS, "<UPPER-UUID>" aliases
    v = _load(voices_dir() / voice_id) if isinstance(voice_id, str) and UUID_RE.fullmatch(voice_id) else None
    if v is None:
        raise RpcError("not_found", "No such voice.")
    return voices_dir() / voice_id, v


def reference_path(voice_id):
    return _find(voice_id)[0] / "reference.wav"


def _clean_name(name):
    name = name.strip() if isinstance(name, str) else ""
    if not name:
        raise RpcError("empty_name", "Give the voice a name.")
    if len(name) > 100:
        raise RpcError("name_too_long", "Use a name of 100 characters or fewer.")
    return name


def _write_json(folder, voice):
    tmp = folder / "voice.json.tmp"
    tmp.write_text(json.dumps(voice, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, folder / "voice.json")


def import_voice(src, name, languages, consent=None, source="imported"):
    """`consent`: a record kept as the voice's "consent", if given (Design's: how a designed voice was made)."""
    name = _clean_name(name)
    if not isinstance(languages, list) or not all(isinstance(l, str) and l in ISO_639_1 for l in languages):
        raise RpcError("bad_language", f"Languages must be 2-letter ISO 639-1 codes: {languages!r}")
    vid = str(uuid.uuid4())
    tmp = voices_dir() / f".tmp-{vid}"
    tmp.mkdir(parents=True)
    try:
        wav = tmp / "reference.wav"
        # absolute path so ffmpeg never reads a "proto:" prefix from the file name
        cmd = [os.environ.get("VS_FFMPEG", "ffmpeg"), "-nostdin", "-v", "error", "-i", str(Path(src).resolve()),
               "-map", "0:a:0", "-t", "30", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(wav)]
        try:
            try:
                subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            except OSError as e:  # the program itself can't be run, whatever the file
                raise RpcError("ffmpeg_missing", "Voice Studio can't run ffmpeg.") from e
            with wave.open(str(wav)) as w:
                seconds = w.getnframes() / w.getframerate()
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, wave.Error, EOFError) as e:
            raise RpcError("unreadable_audio", "No readable audio in that file.") from e
        if seconds < 10:
            raise RpcError("too_short", "That clip has less than 10 seconds of audio.")
        import soundfile as sf
        from scipy.signal import resample_poly
        from . import analyze, stt  # not at the top: analyze imports this module
        x, rate = sf.read(str(wav))
        x16 = resample_poly(x, stt.RATE, rate).astype(np.float32)
        top = stt._speech(x16)[1].max()  # its loudest 32 ms, put at 0 dBFS below: a quiet voice clears the fixed floor
        heard = np.repeat(stt._speech(x16 * 10 ** (-top / 20))[0], stt.FRAME * rate // stt.RATE)[:len(x)]
        # the voice alone: a cough 30 dB over it set the level (-55 LUFS); the DC goes first, or each cut is a loud step
        loudness = analyze._lufs((x[:len(heard)] - x.mean()) * heard, rate)
        if loudness <= -90:  # no voice heard (a tone, music): the whole clip
            loudness = analyze._lufs(x, rate)
        if loudness > -90:  # -27 LUFS like Analyze & Clone's and Design's references: neither TTS backend levels one
            sf.write(str(wav), np.clip(x * 10 ** ((-27 - loudness) / 20), -1, 1), rate, subtype="PCM_16")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        voice = {"id": vid, "name": name, "source": source, "languages": languages, "created_at": now,
                 "duration_s": round(seconds, 1)}
        if consent:
            voice["consent"] = consent
        _write_json(tmp, voice)
        tmp.rename(voices_dir() / vid)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return voice


@register("library.list")
def list_voices(params, emit):
    d = voices_dir()
    found = [_load(p) for p in d.iterdir() if UUID_RE.fullmatch(p.name)] if d.is_dir() else []
    return sorted((v for v in found if v), key=lambda v: v["created_at"], reverse=True)


@register("library.rename")
def rename(params, emit):
    folder, v = _find(params.get("id"))
    v["name"] = _clean_name(params.get("name"))
    _write_json(folder, v)
    return v


@register("library.delete")
def delete(params, emit):
    folder, v = _find(params.get("id"))
    trash = Path(os.environ.get("VS_TRASH_DIR", "~/.Trash")).expanduser()
    trash.mkdir(parents=True, exist_ok=True)
    # no "/", ":" or control chars, no leading dot (Finder would hide it), <= 200 bytes (255-byte name limit)
    safe = re.sub(r"[/:\x00-\x1f\x7f]", "_", v["name"]).lstrip(".")
    safe = safe.encode()[:200].decode(errors="ignore")
    dest = trash / f"{safe}-{folder.name}"
    if dest.exists():
        dest = trash / f"{safe}-{folder.name}-{uuid.uuid4().hex[:8]}"
    shutil.move(folder, dest)
    return {}
