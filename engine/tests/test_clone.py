import io, json, wave
import numpy as np
import pytest

from test_server import SAME, client, rpc_lines, spool, web  # noqa: F401 (fixtures)


@pytest.fixture(autouse=True)
def voices(tmp_path, monkeypatch):
    monkeypatch.setenv("VS_VOICES_DIR", str(tmp_path / "voices"))
    monkeypatch.setenv("VS_TRASH_DIR", str(tmp_path / "trash"))
    return tmp_path / "voices"


def wav(s=2.0, rate=16000, channels=1, level=0.5):
    """`s` seconds of buzzy syllables as 16-bit WAV at any rate, mono or stereo."""
    t = np.arange(int(rate * s)) / rate
    pcm = (32767 * level * np.sign(np.sin(2 * np.pi * 150 * t)) * (t % 0.3 < 0.2)).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.repeat(pcm, channels).tobytes())
    return buf.getvalue()


def save(client, data, **fields):
    return client.post("/api/clone/voice", files={"file": ("sample.wav", data, "audio/wav")},
                       data={"name": "Bob", "languages": "en"} | fields, headers=SAME)


def test_recorded_voice_is_saved_with_no_consent_step(client, voices, spool, tmp_path, monkeypatch):
    monkeypatch.setenv("VS_MODELS_DIR", str(tmp_path / "models"))  # no model on this Mac: Clone needs none
    resp = save(client, wav(12, 44100, 2), name="  Bob ", languages="en, sw")
    assert resp.status_code == 201, resp.text
    v = resp.json()
    folder = voices / v["id"]
    assert json.loads((folder / "voice.json").read_text("utf-8")) == v
    assert (v["name"], v["source"], v["languages"]) == ("Bob", "recorded", ["en", "sw"])
    assert "consent" not in v and sorted(p.name for p in folder.iterdir()) == ["reference.wav", "voice.json"]
    with wave.open(str(folder / "reference.wav")) as w:
        assert (w.getnchannels(), w.getframerate()) == (1, 24000)
    assert v["duration_s"] == pytest.approx(12, abs=0.1)
    assert spool.clean()


@pytest.mark.parametrize("data, fields, code", [
    (wav(5), {}, "too_short"), (b"not audio", {}, "unreadable_audio"), (wav(12), {"name": "   "}, "empty_name"),
    (wav(12), {"languages": "eng"}, "bad_language")], ids=["short", "unreadable", "no name", "bad language"])
def test_the_sample_name_and_languages_are_still_checked(client, voices, spool, data, fields, code):
    resp = save(client, data, **fields)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == code
    assert not voices.exists() or list(voices.iterdir()) == []
    assert spool.clean()


def test_the_spoken_consent_step_is_gone(client):
    assert rpc_lines(client, {"method": "clone.consent_phrase", "params": {"name": "Bob"}}) == [
        {"error": {"code": "unknown_method", "message": "clone.consent_phrase"}}]
    resp = client.post("/api/clone/consent", params={"token": "x"}, content=wav(),
                       headers=SAME | {"Content-Type": "audio/wav"})
    assert resp.status_code == 404
