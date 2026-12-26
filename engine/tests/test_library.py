import json, re, subprocess, uuid, wave
import numpy as np
import pytest
import soundfile as sf

from voicestudio_engine import analyze, library, rpc, tts
from voicestudio_engine.rpc import RpcError

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
R24 = 24000


@pytest.fixture(autouse=True)
def voices(tmp_path, monkeypatch):
    monkeypatch.setenv("VS_VOICES_DIR", str(tmp_path / "voices"))
    monkeypatch.setenv("VS_TRASH_DIR", str(tmp_path / "trash"))
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    return tmp_path / "voices"


@pytest.fixture
def trash(tmp_path):
    return tmp_path / "trash"


def ffmpeg(out, *args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args, str(out)], check=True)
    return out


def tone(seconds):  # 44.1 kHz input; the output must still come out 24 kHz mono
    return ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={seconds}"]


VIDEO = ["-f", "lavfi", "-i", "testsrc=duration=12:size=64x64:rate=10"]


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    (d / "empty.mp3").write_bytes(b"")
    (d / "text.mp3").write_text("this is a text file, not audio\n" * 200)
    return {
        "m4a": ffmpeg(d / "a.m4a", *tone(12), "-ac", "2"),
        "aiff": ffmpeg(d / "a.aiff", *tone(12), "-ac", "2"),
        "mp4": ffmpeg(d / "v.mp4", *VIDEO, *tone(12), "-c:v", "mpeg4", "-ac", "2", "-shortest"),
        "mp4_no_audio": ffmpeg(d / "silent.mp4", *VIDEO, "-c:v", "mpeg4"),
        "short": ffmpeg(d / "short.wav", *tone(5)),
        "long": ffmpeg(d / "long.wav", *tone(45)),
        "empty": d / "empty.mp3",
        "text": d / "text.mp3",
    }


def imp(src, name="Mom", languages=("en",), **kw):
    return library.import_voice(src, name, list(languages), **kw)


def leftovers(voices):
    return sorted(p.name for p in voices.iterdir()) if voices.exists() else []


def call(method, params=None):
    out = []
    rpc.handle({"id": "1", "method": method, "params": params or {}}, send=out.append)
    return out[-1]


# --- import -------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["m4a", "aiff", "mp4"])
def test_import_converts_audio_or_video_to_24k_mono_wav(media, voices, kind):
    v = imp(media[kind])
    with wave.open(str(voices / v["id"] / "reference.wav")) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth(), w.getcomptype()) == (1, 24000, 2, "NONE")
    assert v["duration_s"] == pytest.approx(12, abs=0.1)
    assert leftovers(voices) == [v["id"]]


def test_voice_json_shape(media, voices):
    v = imp(media["m4a"], name="  Mom 🎙️ ", languages=["en", "sw"])
    assert json.loads((voices / v["id"] / "voice.json").read_text("utf-8")) == v
    assert set(v) == {"id", "name", "source", "languages", "created_at", "duration_s"}  # no consent record
    assert UUID_RE.fullmatch(v["id"])
    assert (v["name"], v["source"], v["languages"]) == ("Mom 🎙️", "imported", ["en", "sw"])
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", v["created_at"])
    assert sorted(p.name for p in (voices / v["id"]).iterdir()) == ["reference.wav", "voice.json"]


def test_keeps_only_first_30_seconds(media, voices):
    v = imp(media["long"])
    assert v["duration_s"] == pytest.approx(30, abs=0.1)
    with wave.open(str(voices / v["id"] / "reference.wav")) as w:
        assert w.getnframes() == pytest.approx(30 * 24000, abs=2400)


def tone_at(path, lufs, samples=12 * R24):
    """`samples` (12 s) of 440 Hz at `lufs`, 24 kHz 16-bit: ffmpeg passes it through sample for sample."""
    x = np.sin(2 * np.pi * 440 * np.arange(samples) / R24)
    sf.write(str(path), x * 10 ** ((lufs - analyze._lufs(x, R24)) / 20), R24, subtype="PCM_16")
    return path


@pytest.mark.parametrize("lufs", [-40, -12], ids=["quiet", "loud"])
def test_import_levels_the_reference_to_minus_27_lufs_and_keeps_its_length(tmp_path, voices, lufs):
    v = imp(tone_at(tmp_path / "in.wav", lufs))
    x, rate = sf.read(str(voices / v["id"] / "reference.wav"))
    assert analyze._lufs(x, rate) == pytest.approx(-27, abs=0.5)
    assert (len(x), v["duration_s"]) == (12 * R24, 12.0)


@pytest.mark.parametrize("samples", [12 * R24 - 1, 12 * R24 + 1])
def test_import_levels_a_clip_that_ends_mid_frame(tmp_path, voices, samples):
    # the detector's 32 ms frames, counted back at 24 kHz, can end one sample past such a clip
    v = imp(tone_at(tmp_path / "in.wav", -40, samples))
    x, rate = sf.read(str(voices / v["id"] / "reference.wav"))
    assert (len(x), analyze._lufs(x, rate)) == (samples, pytest.approx(-27, abs=0.5))


@pytest.mark.parametrize("lsb", [0, 1], ids=["digital silence", "an idle microphone"])
def test_silence_imports_unchanged(tmp_path, voices, lsb):
    # +-1 LSB (-92 dBFS) levelled to -27 LUFS would be noise at -20 dBFS; zeros stay zeros at any gain
    x = np.random.default_rng(0).integers(-lsb, lsb + 1, 12 * R24) / 32768
    sf.write(str(tmp_path / "in.wav"), x, R24, subtype="PCM_16")
    v = imp(tmp_path / "in.wav")
    y, _ = sf.read(str(voices / v["id"] / "reference.wav"))
    assert (len(y), v["duration_s"], np.array_equal(y, x)) == (12 * R24, 12.0, True)


def syllables(lufs, seconds=15):
    """Speech to stt's detector, as test_stt's seconds(): a 150 Hz square wave, 0.2 s on, 0.1 s off; 24 kHz."""
    t = np.arange(seconds * R24) / R24
    x = np.sign(np.sin(2 * np.pi * 150 * t)) * (t % 0.3 < 0.2)
    return x * 10 ** ((lufs - analyze._lufs(x, R24)) / 20)


@pytest.mark.parametrize("extra", ["nothing", "a cough", "a DC offset"])
def test_the_voice_is_levelled_whatever_comes_with_it(tmp_path, voices, extra):
    # measured with the whole clip, half a second of noise 30 dB over a quiet voice set the gain: -55 LUFS, not -27
    x, at = syllables(-40), slice(3 * R24, 3 * R24 + R24 // 2)
    if extra == "a cough":
        noise = np.random.default_rng(0).standard_normal(R24 // 2)
        x[at] += noise * 10 ** ((-10 - analyze._lufs(noise, R24)) / 20)
    x += 0.1 if extra == "a DC offset" else 0
    sf.write(str(tmp_path / "in.wav"), np.clip(x, -1, 1), R24, subtype="PCM_16")
    y, rate = sf.read(str(voices / imp(tmp_path / "in.wav")["id"] / "reference.wav"))
    assert analyze._lufs(np.delete(y, at), rate) == pytest.approx(-27, abs=0.5)


@pytest.mark.parametrize("kind,code", [
    ("mp4_no_audio", "unreadable_audio"), ("empty", "unreadable_audio"), ("text", "unreadable_audio"),
    ("short", "too_short"),
])
def test_bad_audio_is_rejected_and_leaves_nothing(media, voices, kind, code):
    with pytest.raises(RpcError) as e:
        imp(media[kind])
    assert e.value.code == code
    assert leftovers(voices) == []


@pytest.mark.parametrize("make", [lambda p: None, lambda p: p.write_text("not a program")],
                         ids=["missing", "not-executable"])
def test_ffmpeg_comes_from_env_and_unrunnable_ffmpeg_is_ffmpeg_missing(media, voices, monkeypatch, make):
    bad = voices.parent / "no-such-ffmpeg"
    make(bad)
    monkeypatch.setenv("VS_FFMPEG", str(bad))
    with pytest.raises(RpcError) as e:
        imp(media["m4a"])
    assert e.value.code == "ffmpeg_missing"
    assert leftovers(voices) == []


def test_unusual_and_duplicate_names_get_their_own_uuid_folders(media, voices):
    names = ["a/b", "🎙️ Mom", "Narrator", "Narrator"]
    vs = [imp(media["aiff"], name=n) for n in names]
    assert [v["name"] for v in vs] == names
    assert all(UUID_RE.fullmatch(v["id"]) for v in vs)
    assert leftovers(voices) == sorted(v["id"] for v in vs)


def test_name_of_100_chars_after_trim_is_accepted(media):
    assert imp(media["aiff"], name="  " + "x" * 100 + " ")["name"] == "x" * 100


@pytest.mark.parametrize("kwargs,code", [
    ({"name": ""}, "empty_name"), ({"name": "   "}, "empty_name"),
    ({"name": "x" * 101}, "name_too_long"),
    ({"languages": ["eng"]}, "bad_language"), ({"languages": ["EN"]}, "bad_language"),
    ({"languages": ["en", "e1"]}, "bad_language"), ({"languages": ["zz"]}, "bad_language"),
])
def test_import_validation(media, voices, kwargs, code):
    with pytest.raises(RpcError) as e:
        imp(media["aiff"], **kwargs)
    assert e.value.code == code
    assert leftovers(voices) == []


def test_every_language_a_page_can_send_is_accepted(media):
    from mlx_whisper.tokenizer import LANGUAGES as WHISPER
    # Import, Clone and Design offer codes of tts.LANGUAGES; Analyze & Clone also the one Whisper heard ("jw": Javanese)
    codes = sorted({*tts.LANGUAGES, *(c for c in WHISPER if len(c) == 2)})
    assert imp(media["aiff"], languages=codes)["languages"] == codes


DESIGNED = {"kind": "designed", "description": "Warm and calm.", "model": "qwen3-tts-voicedesign",
            "date": "2026-12-23T09:58:00Z"}


def test_a_record_passed_in_is_kept_as_the_voices_consent(media, voices):
    # Design's: a designed voice is nobody's, so its record says how it was made
    v = imp(media["m4a"], consent=DESIGNED, source="designed")
    assert (v["source"], v["consent"]) == ("designed", DESIGNED)
    assert json.loads((voices / v["id"] / "voice.json").read_text("utf-8")) == v
    assert leftovers(voices) == [v["id"]]


# --- list / rename / delete / reference_path ------------------------------------------------

def fake_voice(voices, created_at="2026-12-22T10:00:00Z", name="V"):
    vid = str(uuid.uuid4())
    d = voices / vid
    d.mkdir(parents=True)
    (d / "reference.wav").write_bytes(b"RIFF")
    (d / "voice.json").write_text(json.dumps({"id": vid, "name": name, "created_at": created_at}))
    return vid


def test_list_is_newest_first_and_skips_damaged_entries(voices):
    old = fake_voice(voices, "2026-01-01T00:00:00Z")
    new = fake_voice(voices, "2026-06-01T00:00:00Z")
    (voices / fake_voice(voices) / "voice.json").write_text("{not json")
    (voices / fake_voice(voices) / "voice.json").write_text("[1, 2]")
    (voices / fake_voice(voices) / "voice.json").write_text("[" * 100_000 + "]" * 100_000)  # RecursionError in json
    (voices / fake_voice(voices) / "reference.wav").unlink()
    half = fake_voice(voices)
    (voices / half).rename(voices / f".tmp-{half}")  # an import interrupted before its final rename
    (voices / "stray.txt").write_text("x")
    (voices / str(uuid.uuid4())).write_text("a file named like a voice")
    assert [v["id"] for v in call("library.list")["result"]] == [new, old]


def test_list_is_empty_before_any_import():
    assert call("library.list") == {"id": "1", "result": []}


def old_voice(voices, source, consent, created_at):
    """A voice saved before 2026-12-24, when Clone, Import and Analyze & Clone asked for consent: its record, and
    for a recorded voice the consent recording, stay with it."""
    v = {"id": str(uuid.uuid4()), "name": "Mom", "source": source, "languages": ["en"], "created_at": created_at,
         "duration_s": 12.0, "consent": consent}
    d = voices / v["id"]
    d.mkdir(parents=True)
    (d / "reference.wav").write_bytes(b"RIFF")
    if source == "recorded":
        (d / "consent.wav").write_bytes(b"RIFF consent recording")
    (d / "voice.json").write_text(json.dumps(v))
    return v


def test_voices_saved_with_a_consent_record_still_list_play_rename_and_trash(voices, trash):
    recorded = old_voice(voices, "recorded", {
        "kind": "spokenPhrase", "text": "I, Mom, agree to let Voice Studio clone my voice. My code is: apple, river, 42.",
        "heard": "I, Mom, agree to let Voice Studio clone my voice. My code is apple river 42.",
        "date": "2026-12-22T09:58:00Z"}, "2026-12-22T10:00:00Z")
    imported = old_voice(voices, "imported", {
        "kind": "attestation", "text": "I am this person, or I have their permission to clone their voice.",
        "date": "2026-12-21T10:00:00Z"}, "2026-12-21T10:00:00Z")
    assert call("library.list")["result"] == [recorded, imported]
    assert library.reference_path(recorded["id"]) == voices / recorded["id"] / "reference.wav"
    assert call("library.rename", {"id": recorded["id"], "name": "Grandma"})["result"] == {**recorded, "name": "Grandma"}
    assert json.loads((voices / recorded["id"] / "voice.json").read_text())["consent"] == recorded["consent"]
    assert "result" in call("library.delete", {"id": recorded["id"]})
    assert (trash / f"Grandma-{recorded['id']}" / "consent.wav").read_bytes() == b"RIFF consent recording"
    assert call("library.list")["result"] == [imported]


def test_rename_persists(media, voices):
    v = imp(media["aiff"])
    renamed = call("library.rename", {"id": v["id"], "name": "  Grandma "})["result"]
    assert renamed == {**v, "name": "Grandma"}
    assert call("library.list")["result"] == [renamed]
    assert json.loads((voices / v["id"] / "voice.json").read_text("utf-8")) == renamed


@pytest.mark.parametrize("name,code", [("   ", "empty_name"), (None, "empty_name"), ("x" * 101, "name_too_long")])
def test_rename_validates_name(voices, name, code):
    vid = fake_voice(voices, name="Mom")
    assert call("library.rename", {"id": vid, "name": name})["error"]["code"] == code
    assert call("library.list")["result"][0]["name"] == "Mom"


@pytest.mark.parametrize("name,folder", [("a/b", "a_b"), ("🎙️ Mom", "🎙️ Mom"), (".hidden:x", "hidden_x")])
def test_delete_moves_folder_to_trash(voices, trash, name, folder):
    vid = fake_voice(voices, name=name)
    assert call("library.delete", {"id": vid}) == {"id": "1", "result": {}}
    assert leftovers(voices) == []
    assert json.loads((trash / f"{folder}-{vid}" / "voice.json").read_text())["id"] == vid
    assert call("library.list")["result"] == []


def test_delete_never_overwrites_something_already_in_trash(voices, trash):
    vid = fake_voice(voices, name="Narrator")
    clash = trash / f"Narrator-{vid}"
    clash.mkdir(parents=True)
    (clash / "keep").write_text("x")
    call("library.delete", {"id": vid})
    assert (clash / "keep").read_text() == "x" and not (clash / "voice.json").exists()
    assert len(list(trash.iterdir())) == 2 and leftovers(voices) == []


def test_delete_handles_a_100_char_emoji_name(voices, trash):
    vid = fake_voice(voices, name="🎙️" * 50)  # 100 chars but 350 UTF-8 bytes, over the 255-byte file name limit
    assert "result" in call("library.delete", {"id": vid})
    assert [len(p.name.encode()) <= 255 for p in trash.iterdir()] == [True]


def test_reference_path(voices):
    vid = fake_voice(voices)
    assert library.reference_path(vid) == voices / vid / "reference.wav"


@pytest.mark.parametrize("bad", ["../x", "../../etc/passwd", "nope", "", None, "upper", "braces", "unknown", "corrupt",
                                 "escape"])
def test_reference_path_and_methods_reject_bad_ids(voices, bad):
    vid = fake_voice(voices)
    bad = {"upper": vid.upper(), "braces": "{%s}" % vid, "unknown": str(uuid.uuid4())}.get(bad, bad)
    if bad == "corrupt":
        (voices / vid / "voice.json").write_text("{")
        bad = vid
    if bad == "escape":  # a folder outside the library that looks exactly like a voice
        outside = voices.parent / "outside"
        outside.mkdir()
        (outside / "reference.wav").write_bytes(b"RIFF")
        (outside / "voice.json").write_text(json.dumps({"id": "outside", "name": "x", "created_at": "x"}))
        bad = "../outside"
    with pytest.raises(RpcError) as e:
        library.reference_path(bad)
    assert e.value.code == "not_found"
    assert call("library.rename", {"id": bad, "name": "x"})["error"]["code"] == "not_found"
    assert call("library.delete", {"id": bad})["error"]["code"] == "not_found"
