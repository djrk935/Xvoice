import json, re, subprocess, uuid, wave
import pytest

from voicestudio_engine import library, rpc
from voicestudio_engine.rpc import RpcError

CONSENT = "I am this person, or I have their permission to clone their voice."
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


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


def imp(src, name="Mom", languages=("en",), consent=True, **kw):
    return library.import_voice(src, name, list(languages), consent, **kw)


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
    assert set(v) == {"id", "name", "source", "languages", "created_at", "duration_s", "consent"}
    assert UUID_RE.fullmatch(v["id"])
    assert (v["name"], v["source"], v["languages"]) == ("Mom 🎙️", "imported", ["en", "sw"])
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", v["created_at"])
    assert v["consent"] == {"kind": "attestation", "text": CONSENT, "date": v["created_at"]}


def test_keeps_only_first_30_seconds(media, voices):
    v = imp(media["long"])
    assert v["duration_s"] == pytest.approx(30, abs=0.1)
    with wave.open(str(voices / v["id"] / "reference.wav")) as w:
        assert w.getnframes() == pytest.approx(30 * 24000, abs=2400)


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
    ({"consent": False}, "consent_required"), ({"consent": "true"}, "consent_required"),
    ({"consent": None}, "consent_required"),
    ({"languages": ["eng"]}, "bad_language"), ({"languages": ["EN"]}, "bad_language"),
    ({"languages": ["en", "e1"]}, "bad_language"),
])
def test_import_validation(media, voices, kwargs, code):
    with pytest.raises(RpcError) as e:
        imp(media["aiff"], **kwargs)
    assert e.value.code == code
    assert leftovers(voices) == []


SPOKEN = {"kind": "spokenPhrase", "text": "I, Mom, agree to let Voice Studio clone my voice. My code is apple river 42.",
          "date": "2026-12-22T09:58:00Z"}


def test_recorded_voice_keeps_its_spoken_consent_and_the_recording(media, voices):
    v = imp(media["m4a"], consent=SPOKEN, source="recorded", consent_wav=b"RIFF consent recording")
    assert (v["source"], v["consent"]) == ("recorded", SPOKEN)
    assert json.loads((voices / v["id"] / "voice.json").read_text("utf-8")) == v
    assert (voices / v["id"] / "consent.wav").read_bytes() == b"RIFF consent recording"
    assert leftovers(voices) == [v["id"]]


def test_failed_recorded_import_leaves_nothing(media, voices):
    with pytest.raises(RpcError) as e:
        imp(media["short"], consent=SPOKEN, source="recorded", consent_wav=b"RIFF")
    assert e.value.code == "too_short"
    assert leftovers(voices) == []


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
    (voices / fake_voice(voices) / "reference.wav").unlink()
    half = fake_voice(voices)
    (voices / half).rename(voices / f".tmp-{half}")  # an import interrupted before its final rename
    (voices / "stray.txt").write_text("x")
    (voices / str(uuid.uuid4())).write_text("a file named like a voice")
    assert [v["id"] for v in call("library.list")["result"]] == [new, old]


def test_list_is_empty_before_any_import():
    assert call("library.list") == {"id": "1", "result": []}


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
