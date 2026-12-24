import asyncio, io, json, os, re, subprocess, threading, time, types, urllib.parse, wave
import numpy as np
import pytest

from fastapi.testclient import TestClient

from voicestudio_engine import library, narrate, rpc, server, stt, tts
from test_library import fake_voice
from test_server import BASE, PORT, client, post_scope, rpc_lines, web  # noqa: F401 (fixtures)
from test_tts import FakeBackend, FakeMlx, error_rate, fake, installed, me, real, run_in_thread  # noqa: F401 (fixtures)

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TEXT = "First paragraph here.\n\nSecond one, a little longer than the first.\n\n\n  Third.  "
PARAGRAPHS = ["First paragraph here.", "Second one, a little longer than the first.", "Third."]


@pytest.fixture(autouse=True)
def dirs(tmp_path, monkeypatch):
    d = types.SimpleNamespace(renders=tmp_path / "renders", voices=tmp_path / "voices", trash=tmp_path / "trash")
    monkeypatch.setenv("VS_RENDERS_DIR", str(d.renders))
    monkeypatch.setenv("VS_VOICES_DIR", str(d.voices))
    monkeypatch.setenv("VS_TRASH_DIR", str(d.trash))
    return d


def call(method, cancelled=lambda: False, **params):
    """(events, final message) of one RPC call."""
    out = []
    rpc.handle({"id": "1", "method": method, "params": params}, send=out.append, cancelled=cancelled)
    return out[:-1], out[-1]


def create(text=TEXT, **params):
    return call("narrate.create", **({"text": text, "voice_id": None, "language": "en", "expressiveness": 0.5} | params))


def seconds(text):  # what a fake take of `text` lasts: 10 ms a character
    return round(len(text) * 240 / tts.RATE, 3)


# --- narrate.create ------------------------------------------------------------------------

def test_create_renders_each_paragraph_to_its_own_wav(fake, dirs):
    n = create()[1]["result"]
    folder = dirs.renders / n["id"]
    assert set(n) == {"id", "created_at", "voice_id", "language", "expressiveness", "paragraphs"}
    assert UUID_RE.fullmatch(n["id"]) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", n["created_at"])
    assert (n["voice_id"], n["language"], n["expressiveness"]) == (None, "en", 0.5)
    assert n["paragraphs"] == [{"text": t, "status": "done", "duration_s": seconds(t)} for t in PARAGRAPHS]
    assert json.loads((folder / "narration.json").read_text("utf-8")) == n
    for i, t in enumerate(PARAGRAPHS):
        with wave.open(str(folder / f"p{i}.wav")) as w:
            assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 24000, len(t) * 240)
    assert sorted(p.name for p in folder.iterdir()) == ["narration.json", "p0.wav", "p1.wav", "p2.wav"]
    assert fake.takes == [("mlx", t, "en", tts.STUDIO_DEFAULT, 0.5) for t in PARAGRAPHS]


def test_create_speaks_in_the_chosen_voice_language_and_expressiveness(fake, dirs):
    vid = fake_voice(dirs.voices)
    n = create("Habari za asubuhi.", voice_id=vid, language="sw", expressiveness=0.8)[1]["result"]
    assert (n["voice_id"], n["language"], n["expressiveness"]) == (vid, "sw", 0.8)
    assert fake.takes == [("torch", "Habari za asubuhi.", "sw", dirs.voices / vid / "reference.wav", 0.8)]


def test_create_streams_the_narration_first_then_each_paragraph_as_it_finishes(fake):
    events, final = create()
    n = final["result"]
    pending = [{"text": t, "status": "pending", "duration_s": None} for t in PARAGRAPHS]
    assert events[0] == {"event": "narration", "id": "1", "narration": {**n, "paragraphs": pending}}
    assert events[1:] == [e for i, t in enumerate(PARAGRAPHS) for e in (
        {"event": "progress", "id": "1", "fraction": i / 3, "message": f"paragraph {i + 1}/3"},
        {"event": "paragraph", "id": "1", "index": i, "duration_s": seconds(t)})]


def test_long_paragraphs_become_pieces_of_at_most_300_characters(fake):
    text = " ".join(f"Sentence number {i} is here." for i in range(40))
    n = create(text)[1]["result"]
    assert [p["text"] for p in n["paragraphs"]] == tts.split_text(text)
    assert len(n["paragraphs"]) > 1 and all(len(p["text"]) <= 300 for p in n["paragraphs"])


def test_20000_characters_is_the_limit(fake, dirs):
    text = ("Hello there. " * 1600)[:20_000]
    assert "result" in create(text)[1]
    assert create(text + "x")[1]["error"]["code"] == "text_too_long"


@pytest.mark.parametrize("params, code", [
    ({"text": " \n\n \t"}, "empty_text"), ({"text": None}, "empty_text"), ({"text": 42}, "empty_text"),
    ({"text": "* * *\n\n🎉"}, "empty_text"),  # nothing to say: the model would make words up
    ({"text": "x " * 10_001}, "text_too_long"),
    ({"text": "Fine. " + "x" * 301}, "text_too_long"),  # a "word" over 300 characters can't be spoken
    ({"language": "xx"}, "bad_language"), ({"language": None}, "bad_language"),
    ({"expressiveness": 0.2}, "bad_params"), ({"expressiveness": 1.1}, "bad_params"),
    ({"expressiveness": "0.5"}, "bad_params"), ({"expressiveness": True}, "bad_params"),
    ({"voice_id": "1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b"}, "not_found"), ({"voice_id": "../voices"}, "not_found"),
    ({"voice_id": 7}, "not_found")])
def test_create_checks_everything_before_writing_anything(fake, dirs, params, code):
    events, final = create(**params)
    assert final["error"]["code"] == code
    assert events == [] and fake.takes == [] and list(dirs.renders.glob("*")) == []


@pytest.mark.parametrize("language, missing, message", [
    ("en", "chatterbox-mlx-v3", "Download Chatterbox Multilingual in Models first."),
    ("sw", "chatterbox-multilingual", "Download Chatterbox (high quality, slower) in Models first.")])
def test_create_needs_the_models_of_its_language(fake, dirs, installed, language, missing, message):
    (installed / missing / ".complete").unlink()
    events, final = create("Hello.", language=language)
    assert final["error"] == {"code": "model_missing", "message": message}
    assert events == [] and list(dirs.renders.glob("*")) == []


def statuses(nid):
    return [p["status"] for p in call("narrate.get", id=nid)[1]["result"]["paragraphs"]]


def test_closed_page_stops_after_the_current_paragraph_and_keeps_the_finished_ones(fake, dirs):
    events, final = create(cancelled=lambda: len(fake.takes) >= 2)  # closed while paragraph 2 is generated
    assert final["error"]["code"] == "cancelled"
    nid = events[0]["narration"]["id"]
    assert statuses(nid) == ["done", "done", "pending"]  # 2 was finished and kept; 3 never started
    assert [t[1] for t in fake.takes] == PARAGRAPHS[:2]
    assert sorted(p.name for p in (dirs.renders / nid).iterdir()) == ["narration.json", "p0.wav", "p1.wav"]


def test_voice_trashed_mid_run_stops_with_a_clear_error(fake, dirs, monkeypatch):
    vid = fake_voice(dirs.voices)

    class TrashesTheVoice(FakeMlx):  # the voice goes to the Trash while paragraph 1 is generated
        def generate(self, *args):
            if not FakeBackend.takes:
                assert "result" in call("library.delete", id=vid)[1]
            return super().generate(*args)

    monkeypatch.setattr(tts, "_Mlx", TrashesTheVoice)
    events, final = create(voice_id=vid)
    assert final["error"] == {"code": "not_found", "message": "That voice is no longer in the library."}
    assert statuses(events[0]["narration"]["id"]) == ["done", "error", "pending"]


def test_a_failing_paragraph_is_marked_and_stops_the_run(fake, monkeypatch):
    class Breaks(FakeMlx):
        def generate(self, text, *args):
            if text.startswith("Second"):
                raise RuntimeError("the model broke")
            return super().generate(text, *args)

    monkeypatch.setattr(tts, "_Mlx", Breaks)
    events, final = create()
    assert final["error"] == {"code": "internal", "message": "the model broke"}
    assert statuses(events[0]["narration"]["id"]) == ["done", "error", "pending"]


def test_narration_trashed_mid_run_stops_with_a_clear_error(fake, dirs, monkeypatch):
    class TrashesTheNarration(FakeMlx):
        def generate(self, *args):
            if not FakeBackend.takes:
                assert "result" in call("narrate.delete", id=next(dirs.renders.iterdir()).name)[1]
            return super().generate(*args)

    monkeypatch.setattr(tts, "_Mlx", TrashesTheNarration)
    events, final = create()
    assert final["error"] == {"code": "not_found", "message": "That narration was deleted."}
    assert len(fake.takes) == 1 and list(dirs.renders.iterdir()) == []
    (trashed,) = dirs.trash.iterdir()
    assert sorted(p.name for p in trashed.iterdir()) == ["narration.json"]  # nothing written after it left


# --- narrate.get ------------------------------------------------------------------------------

def test_get_returns_the_narration_as_saved(fake):
    n = create()[1]["result"]
    assert call("narrate.get", id=n["id"])[1] == {"id": "1", "result": {**n, "running": None}}


def test_get_says_which_paragraph_a_run_is_on(fake, monkeypatch):
    permits, started = threading.Semaphore(0), []

    class Held(FakeMlx):  # each take waits for a permit
        def generate(self, *args):
            started.append(args[0])
            assert permits.acquire(timeout=5)
            return super().generate(*args)

    monkeypatch.setattr(tts, "_Mlx", Held)
    creating, created = run_in_thread(create)
    assert wait_for(lambda: len(started) == 1)
    nid = next(iter(narrate._running))
    assert call("narrate.get", id=nid)[1]["result"]["running"] == 0  # a reloaded page shows it "Finishing…"
    for _ in PARAGRAPHS:
        permits.release()
    creating.join(5)
    assert "result" in created["result"][1]
    assert call("narrate.get", id=nid)[1]["result"]["running"] is None


@pytest.mark.parametrize("bad", ["1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b", "../renders", "", None, 5, "upper", "outside"])
def test_get_unknown_or_malformed_id_is_not_found(fake, dirs, bad):
    nid = create()[1]["result"]["id"]
    if bad == "outside":  # a folder outside the renders dir that looks exactly like a narration
        (dirs.renders.parent / "outside").mkdir()
        (dirs.renders.parent / "outside" / "narration.json").write_text("{}")
        bad = "../outside"
    assert call("narrate.get", id=nid.upper() if bad == "upper" else bad)[1]["error"]["code"] == "not_found"


# --- narrate.delete -----------------------------------------------------------------------------

def test_delete_moves_the_narration_to_the_trash(fake, dirs):
    nid = create()[1]["result"]["id"]
    assert call("narrate.delete", id=nid)[1] == {"id": "1", "result": {}}
    assert list(dirs.renders.iterdir()) == []
    assert json.loads((dirs.trash / f"narration-{nid}" / "narration.json").read_text("utf-8"))["id"] == nid
    assert call("narrate.get", id=nid)[1]["error"]["code"] == "not_found"


def test_delete_never_overwrites_something_already_in_the_trash(fake, dirs):
    nid = create()[1]["result"]["id"]
    clash = dirs.trash / f"narration-{nid}"
    clash.mkdir(parents=True)
    (clash / "keep").write_text("x")
    assert "result" in call("narrate.delete", id=nid)[1]
    assert (clash / "keep").read_text() == "x" and not (clash / "narration.json").exists()
    assert len(list(dirs.trash.iterdir())) == 2 and list(dirs.renders.iterdir()) == []


@pytest.mark.parametrize("bad", ["1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b", "../renders", None])
def test_delete_unknown_or_malformed_id_is_not_found(fake, dirs, bad):
    nid = create()[1]["result"]["id"]
    assert call("narrate.delete", id=bad)[1]["error"]["code"] == "not_found"
    assert [p.name for p in dirs.renders.iterdir()] == [nid]


# --- narrate.regenerate -------------------------------------------------------------------------

def test_regenerate_retakes_one_paragraph_in_the_narrations_voice_language_and_expressiveness(fake, dirs):
    vid = fake_voice(dirs.voices)
    n = create(voice_id=vid, language="fr", expressiveness=0.7)[1]["result"]
    fake.takes.clear()
    assert call("narrate.regenerate", id=n["id"], index=1)[1] == {"id": "1", "result": n}
    assert fake.takes == [("mlx", PARAGRAPHS[1], "fr", dirs.voices / vid / "reference.wav", 0.7)]


def test_regenerate_with_edited_text(fake, dirs):
    n = create()[1]["result"]
    r = call("narrate.regenerate", id=n["id"], index=2, text="  The third one, edited.\n")[1]["result"]
    edited = "The third one, edited."
    assert r == {**n, "paragraphs": [*n["paragraphs"][:2], {"text": edited, "status": "done", "duration_s": seconds(edited)}]}
    assert call("narrate.get", id=n["id"])[1]["result"] == {**r, "running": None}
    with wave.open(str(dirs.renders / n["id"] / "p2.wav")) as w:
        assert w.getnframes() == len(edited) * 240


def test_regenerate_finishes_what_a_closed_page_left(fake):
    events, _ = create(cancelled=lambda: len(fake.takes) >= 1)
    nid = events[0]["narration"]["id"]
    assert statuses(nid) == ["done", "pending", "pending"]
    for i in (1, 2):
        assert "result" in call("narrate.regenerate", id=nid, index=i)[1]
    assert statuses(nid) == ["done", "done", "done"]


@pytest.mark.parametrize("params, code", [
    ({"id": "1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b"}, "not_found"), ({"id": "../renders"}, "not_found"),
    ({"index": 3}, "not_found"), ({"index": -1}, "not_found"), ({"index": "1"}, "not_found"),
    ({"index": True}, "not_found"), ({"index": None}, "not_found"), ({"index": 1.0}, "not_found"),
    ({"text": " \n "}, "empty_text"), ({"text": 5}, "empty_text"), ({"text": "* * *"}, "empty_text"),
    ({"text": "x " * 10_001}, "text_too_long"), ({"text": "Fine. " + "x" * 301}, "text_too_long")])
def test_regenerate_checks_before_any_take_and_changes_nothing_when_refused(fake, params, code):
    n = create()[1]["result"]
    fake.takes.clear()
    final = call("narrate.regenerate", **({"id": n["id"], "index": 0} | params))[1]
    assert final["error"]["code"] == code
    assert fake.takes == [] and call("narrate.get", id=n["id"])[1]["result"] == {**n, "running": None}


def test_regenerate_after_the_voice_was_trashed_is_a_clear_error(fake, dirs):
    vid = fake_voice(dirs.voices)
    n = create(voice_id=vid)[1]["result"]
    assert "result" in call("library.delete", id=vid)[1]
    final = call("narrate.regenerate", id=n["id"], index=0)[1]
    assert final["error"] == {"code": "not_found", "message": "That voice is no longer in the library."}
    assert call("narrate.get", id=n["id"])[1]["result"] == {**n, "running": None}


def test_a_failed_regenerate_keeps_the_old_take(fake, dirs, monkeypatch):
    n = create()[1]["result"]
    before = (dirs.renders / n["id"] / "p0.wav").read_bytes()

    class Breaks(FakeMlx):
        def generate(self, *args):
            raise RuntimeError("the model broke")

    tts._unload()
    monkeypatch.setattr(tts, "_Mlx", Breaks)
    final = call("narrate.regenerate", id=n["id"], index=0, text="Something else entirely.")[1]
    assert final["error"] == {"code": "internal", "message": "the model broke"}
    assert call("narrate.get", id=n["id"])[1]["result"] == {**n, "running": None}
    assert (dirs.renders / n["id"] / "p0.wav").read_bytes() == before


def test_while_create_runs_finished_paragraphs_regenerate_and_the_rest_are_busy(fake, monkeypatch):
    permits, started = threading.Semaphore(0), []

    class Held(FakeMlx):  # each take waits for a permit
        def generate(self, *args):
            started.append(args[0])
            assert permits.acquire(timeout=5)
            return super().generate(*args)

    monkeypatch.setattr(tts, "_Mlx", Held)
    permits.release()  # paragraph 1 may finish; paragraph 2 then waits
    creating, created = run_in_thread(create)
    assert wait_for(lambda: len(started) == 2)
    nid = next(iter(narrate._running))
    for index in (1, 2):  # being generated / not reached yet
        assert call("narrate.regenerate", id=nid, index=index)[1]["error"]["code"] == "busy"
    regenerating, regenerated = run_in_thread(lambda: call("narrate.regenerate", id=nid, index=0, text="Again.")[1])
    for _ in range(4):  # create's last two takes, this regenerate and the one at the end
        permits.release()
    creating.join(5), regenerating.join(5)
    assert "result" in created["result"][1] and "result" in regenerated["result"]
    final = call("narrate.get", id=nid)[1]["result"]["paragraphs"]
    assert [p["text"] for p in final] == ["Again.", *PARAGRAPHS[1:]] and statuses(nid) == ["done"] * 3
    assert narrate._running == {}
    assert "result" in call("narrate.regenerate", id=nid, index=2)[1]  # free once create is over


def test_closing_the_page_keeps_the_paragraph_it_was_on_and_starts_no_other(web, fake, monkeypatch):
    permits, started = threading.Semaphore(0), []

    class Held(FakeMlx):  # each take waits for a permit
        def generate(self, *args):
            started.append(args[0])
            assert permits.acquire(timeout=5)
            return super().generate(*args)

    monkeypatch.setattr(tts, "_Mlx", Held)
    permits.release()  # paragraph 1 may finish
    body = json.dumps({"method": "narrate.create",
                       "params": {"text": TEXT, "voice_id": None, "language": "en", "expressiveness": 0.5}}).encode()

    async def scenario():
        lines, gone, request = [], asyncio.Event(), [{"type": "http.request", "body": body, "more_body": False}]

        async def receive():
            if request:
                return request.pop(0)
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body" and message["body"]:
                lines.append(json.loads(message["body"]))

        response = asyncio.create_task(server.create_app(PORT)(post_scope("/api/rpc"), receive, send))
        assert await asyncio.to_thread(wait_for, lambda: len(started) == 2)  # paragraph 2 is being generated
        gone.set()  # the page is closed
        await response
        permits.release()
        stopped = await asyncio.to_thread(wait_for, lambda: not narrate._running)
        await asyncio.sleep(0.1)  # the worker's last line needs this loop still open
        return lines, stopped

    lines, stopped = asyncio.run(scenario())
    assert stopped and started == PARAGRAPHS[:2]
    assert statuses(lines[0]["narration"]["id"]) == ["done", "done", "pending"]


def wait_for(cond, seconds=5):
    deadline = time.time() + seconds
    while not cond() and time.time() < deadline:
        time.sleep(0.01)
    return cond()


# --- clean-up at server start -----------------------------------------------------------------

def test_narrations_untouched_for_7_days_go_to_the_trash(fake, dirs):
    old, recent = create()[1]["result"]["id"], create()[1]["result"]["id"]
    (dirs.renders / "keep-me").mkdir()  # not a narration: left alone however old
    for name, days in ((old, 7.01), (recent, 6.9), ("keep-me", 30)):
        t = time.time() - days * 86400
        os.utime(dirs.renders / name, (t, t))
    narrate.trash_old()
    assert sorted(p.name for p in dirs.renders.iterdir()) == sorted([recent, "keep-me"])
    assert json.loads((dirs.trash / f"narration-{old}" / "narration.json").read_text("utf-8"))["id"] == old



def test_a_trash_that_refuses_the_move_never_stops_the_server_starting(fake, dirs, capsys):
    nid = create()[1]["result"]["id"]
    os.utime(dirs.renders / nid, (0, 0))
    dirs.trash.write_text("not a folder")  # as when macOS refuses writes to ~/.Trash
    narrate.trash_old()
    assert [p.name for p in dirs.renders.iterdir()] == [nid]  # kept, to try again at the next start
    assert nid in capsys.readouterr().err

# --- GET /api/narrations/{id}/p/{index}.wav -------------------------------------------------------

def test_paragraph_audio_is_served_as_wav(client, fake, dirs):
    nid = create()[1]["result"]["id"]
    r = client.get(f"/api/narrations/{nid}/p/1.wav")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content == (dirs.renders / nid / "p1.wav").read_bytes()


@pytest.mark.parametrize("path", [
    "/api/narrations/{id}/p/3.wav", "/api/narrations/{id}/p/2.wav", "/api/narrations/{id}/p/01.wav",
    "/api/narrations/{id}/p/-1.wav", "/api/narrations/{id}/p/x.wav", "/api/narrations/{id}/p/0.wav.wav",
    "/api/narrations/{id}/p/0", "/api/narrations/{id}/p/%D9%A1.wav", "/api/narrations/{id}/p/..%2Fnarration.json",
    "/api/narrations/{ID}/p/0.wav", "/api/narrations/1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b/p/0.wav",
    "/api/narrations/not-a-uuid/p/0.wav", "/api/narrations/..%2F..%2Fetc/p/0.wav", "/api/narrations/../../etc/p/0.wav"])
def test_paragraph_audio_404s_unless_a_finished_paragraph_of_a_real_narration(client, fake, path):
    events, _ = create(cancelled=lambda: len(fake.takes) >= 2)  # paragraphs 1 and 2 done, 3 pending
    nid = events[0]["narration"]["id"]
    r = client.get(path.replace("{id}", nid).replace("{ID}", nid.upper()))
    assert r.status_code == 404


# --- GET /api/narrations/{id}/export ---------------------------------------------------------------

def probe(path):
    """(duration, comment tag) as ffprobe reads them."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:format_tags=comment", "-of", "json",
                          str(path)], capture_output=True, text=True, check=True).stdout
    f = json.loads(out)["format"]
    return float(f["duration"]), f.get("tags", {}).get("comment")


def export(client, nid, fmt):
    return client.get(f"/api/narrations/{nid}/export", params={"format": fmt})


@pytest.mark.parametrize("fmt, media_type", [("wav", "audio/wav"), ("mp3", "audio/mpeg"), ("m4a", "audio/mp4")])
def test_export_is_every_paragraph_with_0_4_s_between_labelled_ai_generated(client, fake, tmp_path, fmt, media_type):
    n = create()[1]["result"]
    r = export(client, n["id"], fmt)
    assert r.status_code == 200 and r.headers["content-type"] == media_type
    (tmp_path / f"out.{fmt}").write_bytes(r.content)
    duration, comment = probe(tmp_path / f"out.{fmt}")
    assert comment == "AI-generated by Voice Studio"
    assert duration == pytest.approx(sum(p["duration_s"] for p in n["paragraphs"]) + 2 * 0.4, abs=0.06)


def test_exported_wav_is_exactly_the_paragraphs_and_the_silences(client, fake, tmp_path):
    n = create()[1]["result"]
    (tmp_path / "out.wav").write_bytes(export(client, n["id"], "wav").content)
    with wave.open(str(tmp_path / "out.wav")) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 24000)
        pcm = np.frombuffer(w.readframes(w.getnframes()), "<i2")
    level = (np.float32(0.1) * 32767).astype("<i2")  # what a fake take holds
    parts = [np.full(len(t) * 240, level, "<i2") for t in PARAGRAPHS]
    silence = np.zeros(9600, "<i2")  # 0.4 s
    assert np.array_equal(pcm, np.concatenate([parts[0], silence, parts[1], silence, parts[2]]))


def test_export_before_every_paragraph_is_done_is_409(client, fake):
    events, _ = create(cancelled=lambda: len(fake.takes) >= 2)
    r = export(client, events[0]["narration"]["id"], "mp3")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_ready"


@pytest.mark.parametrize("fmt", ["", "ogg", "WAV", "wav "])
def test_export_format_must_be_wav_mp3_or_m4a(client, fake, fmt):
    r = export(client, create()[1]["result"]["id"], fmt)
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_params"


@pytest.mark.parametrize("nid", ["1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b", "not-a-uuid", "..%2F..%2Fetc"])
def test_export_of_an_unknown_narration_is_404(client, fake, nid):
    create()
    assert client.get(f"/api/narrations/{nid}/export?format=wav").status_code == 404


def disposition(client, text):
    """(ASCII file name, UTF-8 file name) of the export of a narration of `text`."""
    header = export(client, create(text)[1]["result"]["id"], "wav").headers["content-disposition"]
    m = re.fullmatch(r"""attachment; filename="([^"]*)"; filename\*=UTF-8''([A-Za-z0-9%._~-]*)""", header)
    assert m, header
    return m[1], urllib.parse.unquote(m[2])


def test_export_is_named_after_its_first_words(client, fake):
    assert disposition(client, "Hello there, this is the first paragraph of it.\n\nAnd a second one.") == (
        "narration-Hello there this is the first.wav", "narration-Hello there, this is the first.wav")


@pytest.mark.parametrize("text, plain, name", [
    ("Ça va très bien, merci beaucoup mon ami.", "narration-Ca va tres bien merci beaucoup.wav",
     "narration-Ça va très bien, merci beaucoup.wav"),
    ("Привет, мир! Как дела?", "narration.wav", "narration-Привет, мир! Как дела?.wav"),
    ("今天天气很好，所以我们去公园散步。", "narration.wav", "narration-今天天气很好，所以我们去公园散步。.wav")])
def test_export_name_keeps_unicode_with_an_ascii_fallback(client, fake, text, plain, name):
    assert disposition(client, text) == (plain, name)


@pytest.mark.parametrize("text", ['He said "stop"/..\\evil:\r\nX-Injected: yes\u202egnp.exe', "\"'/\\:\t\x00\x7fA",
                                  "\uff02quoted\uff02 \uff0fslash\uff3c"])
def test_export_name_never_carries_quotes_separators_or_control_characters(client, fake, text):
    for name in disposition(client, text):
        assert re.fullmatch(r"narration(-.+)?\.wav", name)
        assert not set(name) & set("\"'/\\:") and all(c.isprintable() for c in name), name


# --- the real models (opt-in: VS_TEST_MODELS_DIR) -----------------------------------------------

EN = "Welcome to the voice studio.\n\nEverything you hear was generated on this computer."
SW = "Habari za asubuhi. Leo ni siku nzuri sana."


@pytest.mark.model
def test_real_narrations_on_both_backends_play_export_and_are_understood(real, web, tmp_path, capsys):
    voice = library.import_voice(real.with_suffix(".aiff"), "Me", ["en"], True)["id"]  # me.aiff, said by `say`
    narrations, report = [], []
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        for language, text in (("en", EN), ("sw", SW)):  # the mlx backend, then the torch one
            for voice_id in (None, voice):  # Studio Default, then a library voice
                started = time.monotonic()
                lines = rpc_lines(c, {"method": "narrate.create", "params": {
                    "text": text, "voice_id": voice_id, "language": language, "expressiveness": 0.5}})
                took, n = time.monotonic() - started, lines[-1].get("result")
                assert n, lines[-1]
                assert [l["event"] for l in lines[:-1]] == ["narration"] + ["progress", "paragraph"] * len(n["paragraphs"])
                assert [p["status"] for p in n["paragraphs"]] == ["done"] * len(tts.split_text(text))
                assert all(p["duration_s"] > 1 for p in n["paragraphs"]), n
                with wave.open(io.BytesIO(c.get(f"/api/narrations/{n['id']}/p/0.wav").content)) as w:
                    assert w.getnframes() / w.getframerate() == pytest.approx(n["paragraphs"][0]["duration_s"], abs=0.001)
                narrations.append(n)
                report.append(f"{language} {'library voice' if voice_id else 'Studio Default'}: {len(n['paragraphs'])} "
                              f"paragraphs, {sum(p['duration_s'] for p in n['paragraphs']):.1f} s of audio in {took:.1f} s")
        tts._unload()  # Whisper next: never beside a TTS model on this Mac
        for n in narrations:
            expected = sum(p["duration_s"] for p in n["paragraphs"]) + 0.4 * (len(n["paragraphs"]) - 1)
            for fmt in ("wav", "mp3", "m4a"):
                r = c.get(f"/api/narrations/{n['id']}/export", params={"format": fmt})
                assert r.status_code == 200
                (tmp_path / f"{n['id']}.{fmt}").write_bytes(r.content)
                duration, comment = probe(tmp_path / f"{n['id']}.{fmt}")
                assert comment == "AI-generated by Voice Studio"
                assert duration == pytest.approx(expected, abs=0.1), (n["language"], fmt)
                report.append(f"  {n['language']} {fmt}: {duration:.3f} s, expected {expected:.3f} s")
            if n["language"] == "en":
                heard = stt.transcribe(tmp_path / f"{n['id']}.m4a", "en")["text"]
                report.append(f"  Whisper heard {heard!r}: word error {error_rate(EN, heard):.2f}")
                assert error_rate(EN, heard) <= 0.25, heard
    with capsys.disabled():
        print("\n" + "\n".join(report))
