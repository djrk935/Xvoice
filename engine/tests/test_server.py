import asyncio, contextlib, gc, json, os, signal, socket, stat, subprocess, sys, tempfile, threading, time, types, uuid
import urllib.request, webbrowser
import numpy as np
import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

import voicestudio_engine
from voicestudio_engine import rpc, server, stt
from voicestudio_engine.rpc import RpcError
from test_stt import FakeWhisper, installed, real_model, speech, wav_bytes, whisper  # noqa: F401 (fixtures)

PORT = 8799  # not the default, to prove the port is a parameter
BASE = f"http://127.0.0.1:{PORT}"
SAME = {"Origin": BASE}
VID = "1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b"


@pytest.fixture
def web(tmp_path, monkeypatch):
    d = tmp_path / "web"
    d.mkdir()
    (d / "index.html").write_text("<h1>Voice Studio</h1>")
    (d / "app.js").write_text("console.log(1)")
    monkeypatch.setattr(server, "WEB_DIR", d)
    return d


@pytest.fixture
def client(web):
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        yield c


@pytest.fixture
def lib(monkeypatch):
    """A fake library module, so these tests don't depend on library.py."""
    fake = types.SimpleNamespace(calls=[])
    monkeypatch.setitem(sys.modules, "voicestudio_engine.library", fake)
    monkeypatch.setattr(voicestudio_engine, "library", fake, raising=False)
    return fake


def deleted_but_open():
    """This process's fds on files already unlinked: disk space nothing can free until they close."""
    found = set()
    for fd in map(int, os.listdir("/dev/fd")):
        try:
            st = os.fstat(fd)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 0:
            found.add((fd, st.st_ino))
    return found


@pytest.fixture
def spool(tmp_path, monkeypatch):
    """Where uploads are spooled; `spool.clean()` = nothing left on disk and no upload file left open.
    The cyclic GC is paused so a file only it would close shows up as a leak."""
    d = tmp_path / "spool"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    before = deleted_but_open()
    gc.disable()
    yield types.SimpleNamespace(clean=lambda: list(d.iterdir()) == [] and deleted_but_open() <= before)
    gc.enable()


# --- Guard -----------------------------------------------------------------

@pytest.mark.parametrize("host", ["evil.example:8799", "127.0.0.1:1234", "127.0.0.1", "evil.example"])
def test_foreign_host_is_forbidden(client, host):
    r = client.get("/", headers={"Host": host})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"


def test_localhost_host_is_allowed(client):
    assert client.get("/", headers={"Host": f"localhost:{PORT}"}).status_code == 200


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://evil.example"}, {"Origin": "http://127.0.0.1:1234"},
                                     {"Origin": "null"}])
@pytest.mark.parametrize("path", ["/api/rpc", "/api/transcribe", "/api/stt", "/api/clone/voice"])
def test_post_without_our_origin_is_forbidden(client, headers, path):
    r = client.post(path, json={"method": "ping"}, headers=headers)
    assert r.status_code == 403


@pytest.mark.parametrize("origin", [BASE, f"http://localhost:{PORT}"])
def test_same_origin_post_is_allowed(client, origin):
    assert client.post("/api/rpc", json={"method": "ping"}, headers={"Origin": origin}).status_code == 200


@pytest.mark.parametrize("req", [("GET", "/", {}), ("GET", "/static/app.js", {}), ("GET", "/", {"Host": "evil.example"}),
                                 ("POST", "/api/rpc", SAME)])
def test_no_response_may_be_framed(client, req):
    # A framed page's clicks carry our own Origin, so the Origin check alone can't stop clickjacking.
    method, path, headers = req
    r = client.request(method, path, headers=headers, json={"method": "ping"} if method == "POST" else None)
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_page_may_play_a_file_the_user_chose(client):
    # Transcribe plays the chosen file from a blob: URL; under default-src 'self' alone Chrome refuses to load it
    assert "media-src 'self' blob:" in client.get("/").headers["content-security-policy"]


# --- Static ----------------------------------------------------------------

def test_index_and_static_files_are_served(client):
    assert "Voice Studio" in client.get("/").text
    assert client.get("/static/app.js").text == "console.log(1)"


# --- /api/rpc --------------------------------------------------------------

def rpc_lines(client, body):
    r = client.post("/api/rpc", content=body if isinstance(body, str) else json.dumps(body), headers=SAME)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in r.text.splitlines()]


def test_rpc_ping_streams_result(client):
    assert rpc_lines(client, {"method": "ping", "params": {}}) == [{"result": {"version": "0.1.0"}}]


def test_rpc_progress_lines_come_before_result(web, monkeypatch):
    monkeypatch.setenv("VS_ENGINE_DEBUG", "1")
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        lines = rpc_lines(c, {"method": "debug.progress"})
    assert lines[0] == {"event": "progress", "fraction": 0.25, "message": "step 0.25"}
    assert [m["fraction"] for m in lines[:-1]] == [0.25, 0.5, 1.0]
    assert lines[-1] == {"result": {}}


def test_rpc_stt_languages_is_registered(client):
    (line,) = rpc_lines(client, {"method": "stt.languages"})
    assert {"code": "en", "name": "English"} in line["result"]


def test_rpc_passes_any_event_a_handler_emits_through(client):
    @rpc.register("test.events")
    def events(params, emit):
        emit(0.5, "half way")
        emit({"event": "paragraph", "index": 0, "duration_s": 1.5})
        return {}

    try:
        assert rpc_lines(client, {"method": "test.events"}) == [
            {"event": "progress", "fraction": 0.5, "message": "half way"},
            {"event": "paragraph", "index": 0, "duration_s": 1.5}, {"result": {}}]
    finally:
        rpc.HANDLERS.pop("test.events", None)


def test_rpc_narrate_and_tts_methods_are_registered(client):
    assert {"narrate.create", "narrate.regenerate", "narrate.get", "narrate.delete", "tts.languages"} <= set(rpc.HANDLERS)
    (line,) = rpc_lines(client, {"method": "narrate.get", "params": {"id": "nope"}})
    assert line["error"]["code"] == "not_found"


def test_rpc_unknown_method(client):
    assert rpc_lines(client, {"method": "nope"}) == [{"error": {"code": "unknown_method", "message": "nope"}}]


@pytest.mark.parametrize("body", ["not json", "", "[1, 2]", '{"params": {}}', '{"method": "ping", "params": [1]}'])
def test_rpc_malformed_body_is_bad_params(client, body):
    assert rpc_lines(client, body) == [{"error": {"code": "bad_params", "message": "malformed request"}}]


def test_rpc_handler_keeps_running_after_client_disconnects(web):
    app = server.create_app(PORT)
    gate, done = threading.Event(), threading.Event()

    @rpc.register("test.slow")
    def slow(params, emit):
        gate.wait(5)
        emit(0.5, "still going")  # the client is gone by now
        done.set()
        return {}

    async def scenario():
        await raw_post(app, "/api/rpc", b'{"method": "test.slow"}', more_body=False)
        gate.set()
        return await asyncio.to_thread(done.wait, 5)

    try:
        assert asyncio.run(scenario())
    finally:
        rpc.HANDLERS.pop("test.slow", None)


def test_rpc_handler_can_tell_the_client_has_gone(web):
    # narrate.create stops after the paragraph it is on when the page is closed
    app = server.create_app(PORT)
    seen = threading.Event()

    @rpc.register("test.watch")
    def watch(params, emit):
        if wait_for(emit.cancelled, 5):
            seen.set()
        return {}

    async def scenario():
        await raw_post(app, "/api/rpc", b'{"method": "test.watch"}', more_body=False)
        saw = await asyncio.to_thread(seen.wait, 5)
        await asyncio.sleep(0.1)  # the worker's last line needs this loop still open
        return saw

    try:
        assert asyncio.run(scenario())
    finally:
        rpc.HANDLERS.pop("test.watch", None)


async def raw_post(app, path, *chunks, more_body=True, content_type=None, query=b""):
    """Raw ASGI POST: the body in `chunks`, then (if more_body) the client goes away. Returns the status sent."""
    messages = [{"type": "http.request", "body": c, "more_body": True} for c in chunks]
    messages[-1]["more_body"] = more_body
    sent = []

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    with contextlib.suppress(ClientDisconnect):
        await app(post_scope(path, content_type, query), receive, send)  # returns (or raises) once the disconnect is seen
    return next((m["status"] for m in sent if m["type"] == "http.response.start"), None)


def post_scope(path, content_type=None, query=b""):
    headers = [(b"host", f"127.0.0.1:{PORT}".encode()), (b"origin", BASE.encode())]
    if content_type:
        headers.append((b"content-type", content_type.encode()))
    # no "spec_version": 2.0, so Starlette watches for the disconnect itself, as it does under uvicorn (2.3)
    return {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
            "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": query,
            "root_path": "", "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", PORT), "headers": headers}


# --- POST /api/voices --------------------------------------------------------

def upload(client, data=b"media bytes", **fields):
    form = {"name": "Mom", "languages": "en, sw"} | fields
    return client.post("/api/voices", files={"file": ("clip.mp4", data, "video/mp4")}, data=form, headers=SAME)


@pytest.mark.parametrize("data", [b"media bytes", b""])
def test_upload_imports_voice_with_no_consent_box(client, lib, spool, data):
    def import_voice(src, name, languages):
        lib.calls.append((src.read_bytes(), name, languages))
        return {"id": VID, "name": name}
    lib.import_voice = import_voice
    r = upload(client, data)
    assert r.status_code == 201
    assert r.json() == {"id": VID, "name": "Mom"}
    assert lib.calls == [(data, "Mom", ["en", "sw"])]
    assert spool.clean()


def test_upload_import_error_is_400(client, lib, spool):
    def import_voice(src, name, languages):
        raise RpcError("too_short", "less than 10 s")
    lib.import_voice = import_voice
    r = upload(client)
    assert r.status_code == 400
    assert r.json() == {"error": {"code": "too_short", "message": "less than 10 s"}}
    assert spool.clean()


def test_oversize_upload_is_413_and_leaves_nothing(client, lib, spool, monkeypatch):
    monkeypatch.setattr(server, "MAX_UPLOAD", 1000)
    lib.import_voice = lambda *a: pytest.fail("must not import an oversize upload")
    r = upload(client, b"x" * 2000)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "file_too_large"
    assert spool.clean()


@pytest.mark.parametrize("extra, status", [(0, 201), (1, 413)])
def test_the_upload_limit_is_the_file_s_own_size(client, lib, spool, monkeypatch, extra, status):
    # as the page checks it, in decimal units as Finder shows sizes: the form's other bytes don't count
    limits = server.MAX_UPLOAD, server.MAX_ANALYZE
    monkeypatch.setattr(server, "MAX_UPLOAD", 1000)
    lib.import_voice = lambda src, name, languages: {"id": VID, "bytes": src.stat().st_size}
    r = upload(client, b"x" * (1000 + extra))
    assert r.status_code == status and (status == 413 or r.json()["bytes"] == 1000)
    assert spool.clean() and limits == (500_000_000, 4_000_000_000)


def test_a_form_far_bigger_than_its_file_is_413(client, lib, spool):
    # its other fields are 64 KB each at most and held in memory, but nothing limits how many there are
    lib.import_voice = lambda *a: pytest.fail("must not import")
    r = upload(client, b"x" * 10, **{f"f{i}": "x" * 60_000 for i in range(server.MAX_FIELDS // 60_000 + 1)})
    assert r.status_code == 413 and r.json()["error"]["code"] == "file_too_large"
    assert spool.clean()


@pytest.mark.parametrize("kw", [{"data": {"name": "Mom"}}, {"json": {"name": "Mom"}}, {"content": b"junk"}])
def test_upload_without_file_is_bad_params(client, lib, spool, kw):
    lib.import_voice = lambda *a: pytest.fail("nothing to import")
    r = client.post("/api/voices", headers=SAME, **kw)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "bad_params"
    assert spool.clean()


def test_upload_with_huge_text_field_is_bad_params(client, lib, spool):
    lib.import_voice = lambda *a: pytest.fail("must not import")
    r = upload(client, name="x" * 100_000)  # text fields are held in memory, so they are capped
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "bad_params"
    assert spool.clean()


FILE_PART = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.mp4"\r\n\r\n'


@pytest.mark.parametrize("ctype, body", [("application/octet-stream", b"media bytes"),
                                         ("multipart/form-data; boundary=b", FILE_PART + b"cut off, no end boundary")])
def test_upload_with_no_complete_file_part_is_bad_params(client, lib, spool, ctype, body):
    lib.import_voice = lambda *a: pytest.fail("nothing complete to import")
    r = client.post("/api/voices", content=body, headers=SAME | {"Content-Type": ctype})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "bad_params"
    assert spool.clean()


def test_upload_cut_off_by_disconnect_leaves_nothing(web, lib, spool):
    lib.import_voice = lambda *a: pytest.fail("nothing complete to import")
    asyncio.run(raw_post(server.create_app(PORT), "/api/voices", FILE_PART + b"x" * 5000,
                         content_type="multipart/form-data; boundary=b"))
    assert spool.clean()


def test_upload_going_over_the_cap_mid_file_is_413_and_leaves_nothing(web, lib, spool, monkeypatch):
    monkeypatch.setattr(server, "MAX_UPLOAD", 1000)
    lib.import_voice = lambda *a: pytest.fail("must not import an oversize upload")
    status = asyncio.run(raw_post(server.create_app(PORT), "/api/voices", FILE_PART + b"x" * 600, b"x" * 600,
                                  content_type="multipart/form-data; boundary=b"))
    assert status == 413
    assert spool.clean()


# --- POST /api/transcribe ----------------------------------------------------

def transcribe(client, data, filename="a.wav", **fields):
    r = client.post("/api/transcribe", files={"file": (filename, data, "audio/wav")}, data=fields, headers=SAME)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in r.text.splitlines()]


def spy_messages(monkeypatch):
    """Every progress message stt.transcribe sends, as it is sent."""
    seen, real = [], stt.transcribe

    def spy(audio, language="auto", progress=None, cancelled=None):
        return real(audio, language, lambda f, m: (seen.append(m), progress(f, m)), cancelled)
    monkeypatch.setattr(stt, "transcribe", spy)
    return seen


def test_transcribe_streams_progress_then_result(client, whisper, spool):
    lines = transcribe(client, wav_bytes(65))
    assert lines[0] == {"event": "progress", "fraction": 0, "message": "Loading model"}
    fractions = [m["fraction"] for m in lines[1:-1]]
    assert all(m["message"] == "Transcribing" for m in lines[1:-1])
    assert len(fractions) == 3 and fractions == sorted(fractions) and fractions[-1] == 1.0
    result = lines[-1]["result"]
    assert (result["language"], result["text"], result["duration_s"]) == ("en", "Hello there.", 65.0)
    assert result["srt"] == "1\n00:00:00,000 --> 00:00:01,500\nHello there.\n\n"
    (audio, kw), = whisper.calls
    assert len(audio) == 65 * 16000 and kw["language"] == "en" and whisper.heard == [True]  # auto: detected first
    assert spool.clean()


def test_transcribe_language_field(client, whisper, spool):
    assert transcribe(client, wav_bytes(1), language="fr")[-1]["result"]["language"] == "fr"
    assert whisper.calls[0][1]["language"] == "fr"


@pytest.mark.parametrize("data, code", [(b"this is a text file, not audio\n" * 50, "unreadable_audio")])
def test_transcribe_error_is_the_final_line(client, whisper, spool, data, code):
    lines = transcribe(client, data, filename="a.mp3")
    assert lines[-1]["error"]["code"] == code
    assert whisper.calls == [] and spool.clean()


def test_transcribe_bad_language_is_the_final_line(client, whisper, spool):
    assert transcribe(client, wav_bytes(1), language="xx")[-1]["error"]["code"] == "bad_language"
    assert spool.clean()


def test_transcribe_without_file_is_bad_params(client, whisper, spool):
    r = client.post("/api/transcribe", data={"language": "en"}, headers=SAME)
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_params"
    assert spool.clean()


def test_transcribe_oversize_is_413_and_leaves_nothing(client, whisper, spool, monkeypatch):
    monkeypatch.setattr(server, "MAX_UPLOAD", 1000)
    r = client.post("/api/transcribe", files={"file": ("a.wav", b"x" * 2000)}, headers=SAME)
    assert r.status_code == 413 and r.json()["error"]["code"] == "file_too_large"
    assert whisper.calls == [] and spool.clean()


def multipart(data, **fields):
    body = b"".join(f'--b\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                    for k, v in fields.items())
    return body + FILE_PART + data + b"\r\n--b--\r\n"


async def post_and_leave(app, path, body, leave):
    """Raw ASGI POST of a whole multipart `body`; the client goes away as soon as leave(lines so far) is true."""
    gone, lines, messages = asyncio.Event(), [], [{"type": "http.request", "body": body, "more_body": False}]
    if leave(lines):
        gone.set()

    async def receive():
        if messages:
            return messages.pop(0)
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and message["body"]:
            lines.append(json.loads(message["body"]))
            if leave(lines):
                gone.set()

    await app(post_scope(path, "multipart/form-data; boundary=b"), receive, send)
    return lines


LOADING = {"event": "progress", "fraction": 0, "message": "Loading model"}


@pytest.mark.parametrize("leave", [lambda lines: lines == [LOADING],
                                   lambda lines: True],  # gone before the first line: no generator code runs
                         ids=["after the first line", "before any line"])
def test_disconnect_cancels_transcription_releases_lock_and_removes_upload(web, whisper, spool, leave):
    whisper.gate = threading.Event()

    async def scenario():
        lines = await post_and_leave(server.create_app(PORT), "/api/transcribe", multipart(wav_bytes(95)), leave)
        whisper.gate.set()  # the first 30 s window finishes; its progress update sees the cancel
        stopped = await asyncio.to_thread(wait_for, lambda: not stt.busy() and spool.clean(), 5)
        await asyncio.sleep(0.1)  # the worker's last line needs this loop still open
        return lines, stopped

    lines, stopped = asyncio.run(scenario())
    assert lines in ([], [LOADING])
    assert stopped and whisper.windows <= 1  # stopped reading the file or after one window, not all four
    with TestClient(server.create_app(PORT), base_url=BASE) as c:  # and the next transcription works
        assert transcribe(c, wav_bytes(1))[-1]["result"]["text"] == "Hello there."


def test_second_transcription_waits_then_both_finish(client, whisper, spool, monkeypatch):
    seen = spy_messages(monkeypatch)
    whisper.gate = threading.Event()
    first, second = {}, {}
    t1 = threading.Thread(target=lambda: first.update(lines=transcribe(client, wav_bytes(1))))
    t1.start()
    assert whisper.inside.wait(5)
    t2 = threading.Thread(target=lambda: second.update(lines=transcribe(client, wav_bytes(2))))
    t2.start()
    assert wait_for(lambda: "Waiting for another transcription to finish" in seen, 5)
    whisper.gate.set()
    t1.join(10), t2.join(10)
    assert second["lines"][0] == {"event": "progress", "fraction": 0,
                                  "message": "Waiting for another transcription to finish"}
    assert "result" in first["lines"][-1] and "result" in second["lines"][-1]
    assert "Waiting for another transcription to finish" not in [m.get("message") for m in first["lines"]]
    assert spool.clean()


# --- POST /api/stt -------------------------------------------------------------

def dictate(client, data, query=""):
    return client.post(f"/api/stt{query}", content=data, headers=SAME | {"Content-Type": "audio/wav"})


def test_stt_returns_text(client, whisper):
    r = dictate(client, wav_bytes(1))
    assert r.status_code == 200
    assert r.json() == {"text": "Hello there.", "language": "en", "duration_s": 1.0}
    (audio, kw), = whisper.calls
    assert audio.dtype == np.float32 and len(audio) == 16000 and set(np.unique(audio)) == {-0.5, 0.0, 0.5}
    assert kw["language"] == "en" and whisper.heard == [True]


def test_stt_language_query(client, whisper):
    assert dictate(client, wav_bytes(1), "?language=es").json()["language"] == "es"
    r = dictate(client, wav_bytes(1), "?language=xx")
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_language"


def test_stt_model_missing(client, whisper, installed):
    (installed / ".complete").unlink()
    r = dictate(client, wav_bytes(1))
    assert r.status_code == 400 and r.json()["error"]["code"] == "model_missing"


def test_stt_under_0_3_s_is_empty_without_the_model(client, whisper):
    r = dictate(client, wav_bytes(0.2))
    assert r.status_code == 200 and r.json()["text"] == ""
    assert whisper.calls == []


@pytest.mark.parametrize("data", [wav_bytes(1, rate=44100), wav_bytes(1, rate=48000), wav_bytes(1, channels=2),
                                  wav_bytes(1, width=1), wav_bytes(1, width=4), b"not a wav file at all", b"",
                                  wav_bytes(1)[:30],
                                  # its fmt chunk runs past the RIFF chunk: wave raises RuntimeError
                                  wav_bytes(1)[:16] + (1 << 20).to_bytes(4, "little") + wav_bytes(1)[20:]])
def test_stt_wrong_format_is_bad_audio(client, whisper, data):
    r = dictate(client, data)
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_audio"
    assert whisper.calls == []


def test_stt_over_50_mb_is_413(client, whisper, monkeypatch):
    assert server.MAX_STT == 50_000_000
    body = wav_bytes(1)
    monkeypatch.setattr(server, "MAX_STT", len(body))
    assert dictate(client, body).status_code == 200  # exactly the limit
    monkeypatch.setattr(server, "MAX_STT", len(body) - 1)
    r = dictate(client, body)
    assert r.status_code == 413 and r.json()["error"]["code"] == "file_too_large"
    assert len(whisper.calls) == 1


def test_stt_is_busy_while_a_file_transcribes(client, whisper, spool):
    whisper.gate = threading.Event()
    t = threading.Thread(target=lambda: transcribe(client, wav_bytes(1)))
    t.start()
    assert whisper.inside.wait(5)
    started = time.time()
    r = dictate(client, wav_bytes(1))
    assert time.time() - started < 2  # immediately, not queued behind the file
    assert r.status_code == 409 and r.json()["error"]["code"] == "busy"
    whisper.gate.set()
    t.join(10)
    assert dictate(client, wav_bytes(1)).status_code == 200  # free again once the file is done


def test_stt_waits_behind_another_dictation_instead_of_409(client, whisper):
    whisper.gate = threading.Event()
    first = {}
    t = threading.Thread(target=lambda: first.update(r=dictate(client, wav_bytes(1))))
    t.start()
    assert whisper.inside.wait(5)
    threading.Timer(0.3, whisper.gate.set).start()
    r = dictate(client, wav_bytes(1))  # e.g. the final request while an interim one is still running
    t.join(10)
    assert r.status_code == first["r"].status_code == 200


@pytest.mark.model
def test_real_stt_dictation(web, real_model, speech):
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        r = dictate(c, speech["wav16k"].read_bytes())
    assert r.status_code == 200
    assert "test recording" in r.json()["text"].lower() and r.json()["language"] == "en"


# --- GET /api/voices/{id}/audio ----------------------------------------------

@pytest.fixture
def voice(lib, tmp_path):
    wav = tmp_path / "reference.wav"
    wav.write_bytes(b"RIFFwav")

    def reference_path(voice_id):
        if voice_id != VID:
            raise RpcError("not_found", voice_id)
        return wav
    lib.reference_path = reference_path


def test_audio_is_served_as_wav(client, voice):
    r = client.get(f"/api/voices/{VID}/audio")
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/wav"
    assert r.content == b"RIFFwav"


def test_audio_404_for_non_uuid(client, voice):
    r = client.get("/api/voices/not-a-uuid/audio")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_audio_404_for_path_traversal(client, tmp_path, monkeypatch):
    # %2E%2E reaches the route as the id "..": the real library must refuse the voice-like folder above it
    monkeypatch.setenv("VS_VOICES_DIR", str(tmp_path / "voices"))
    (tmp_path / "voices").mkdir()
    (tmp_path / "reference.wav").write_bytes(b"RIFF outside")
    (tmp_path / "voice.json").write_text(json.dumps({"id": "..", "name": "Outside", "created_at": "x"}))
    r = client.get("/api/voices/%2E%2E/audio")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"  # the route's answer, not the router's


def test_debug_methods_are_unknown_without_the_debug_switch():
    # HANDLERS is global, and tests here load debug.py: only a fresh process shows what a real engine has
    code = ("import json; from fastapi.testclient import TestClient; from voicestudio_engine import library, models, "
            "rpc, server; c = TestClient(server.create_app(8799), base_url='http://127.0.0.1:8799'); "
            "r = c.post('/api/rpc', json={'method': 'debug.env', 'params': {'name': 'HOME'}}, "
            "headers={'Origin': 'http://127.0.0.1:8799'}); "
            "print(json.dumps([r.json(), [m for m in rpc.HANDLERS if m.startswith('debug.')]]))")
    env = {k: v for k, v in os.environ.items() if k != "VS_ENGINE_DEBUG"}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [{"error": {"code": "unknown_method", "message": "debug.env"}}, []]


# --- Launcher ----------------------------------------------------------------

@pytest.fixture
def launch(monkeypatch, tmp_path, lib):
    for k in ("VS_MODELS_DIR", "VS_VOICES_DIR", "VS_RENDERS_DIR", "VS_PORT", "VS_NO_BROWSER", "VS_PARENT_PID",
              "HF_HUB_OFFLINE"):
        monkeypatch.delenv(k, raising=False)  # restored after the test
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("VS_TRASH_DIR", str(tmp_path / "trash"))
    seen = types.SimpleNamespace(config=None, opened=[])

    class FakeServer:
        def __init__(self, config):
            seen.config = config
            self.started = False

        def run(self):
            self.started = True

    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(webbrowser, "open", seen.opened.append)
    return seen


def wait_for(cond, seconds=2):
    deadline = time.time() + seconds
    while not cond() and time.time() < deadline:
        time.sleep(0.02)
    return cond()


def test_main_defaults(launch, tmp_path):
    server.main()
    support = tmp_path / "Library" / "Application Support" / "VoiceStudio"
    assert os.environ["VS_MODELS_DIR"] == str(support / "models")
    assert os.environ["VS_VOICES_DIR"] == str(support / "voices")
    assert os.environ["VS_RENDERS_DIR"] == str(support / "renders")
    assert (support / "models").is_dir() and (support / "voices").is_dir() and (support / "renders").is_dir()
    assert os.environ["HF_HUB_OFFLINE"] == "1"
    assert (launch.config.host, launch.config.port) == ("127.0.0.1", 8765)
    assert wait_for(lambda: launch.opened) and launch.opened == ["http://127.0.0.1:8765"]


def test_main_respects_env(launch, tmp_path, monkeypatch):
    monkeypatch.setenv("VS_PORT", "9123")
    monkeypatch.setenv("VS_NO_BROWSER", "1")
    monkeypatch.setenv("VS_MODELS_DIR", str(tmp_path / "m"))
    monkeypatch.setenv("VS_VOICES_DIR", str(tmp_path / "v"))
    monkeypatch.setenv("VS_RENDERS_DIR", str(tmp_path / "r"))
    server.main()
    assert (tmp_path / "m").is_dir() and (tmp_path / "v").is_dir() and (tmp_path / "r").is_dir()
    assert launch.config.port == 9123
    time.sleep(0.3)
    assert launch.opened == []


def test_main_moves_narrations_untouched_for_7_days_to_the_trash(launch, tmp_path, monkeypatch):
    renders = tmp_path / "Library" / "Application Support" / "VoiceStudio" / "renders"
    old, recent = renders / str(uuid.uuid4()), renders / str(uuid.uuid4())
    for folder, days in ((old, 8), (recent, 1)):
        folder.mkdir(parents=True)
        (folder / "narration.json").write_text("{}")
        os.utime(folder, (time.time() - days * 86400,) * 2)
    monkeypatch.setenv("VS_NO_BROWSER", "1")
    server.main()
    assert [p.name for p in renders.iterdir() if p.is_dir()] == [recent.name]  # beside the engine's lock file
    assert [p.name for p in (tmp_path / "trash").iterdir()] == [f"narration-{old.name}"]


def answers(url):
    try:
        with urllib.request.urlopen(url, timeout=1):
            return True
    except OSError:
        return False


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"])
@pytest.mark.parametrize("path, body, headers", [
    ("/api/rpc", b'{"method": "debug.sleep", "params": {"seconds": 60}}', {}),
    ("/api/transcribe", multipart(wav_bytes(1)), {"Content-Type": "multipart/form-data; boundary=b"})],
    ids=["rpc", "transcription"])
def test_a_signal_stops_the_engine_while_a_stream_is_open(tmp_path, sig, path, body, headers):
    # uvicorn waited for open streams to end, and the interpreter for a download's pool threads (debug.sleep's); a
    # transcription's own thread, still decoding when the engine ended, never removed its upload (up to 500 MB)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base, tmp, ffmpeg = f"http://127.0.0.1:{port}", tmp_path / "tmp", tmp_path / "ffmpeg"
    tmp.mkdir()
    ffmpeg.write_text("#!/bin/sh\nexec sleep 10\n")  # a decode that outlasts the 2 s the engine gives open streams
    ffmpeg.chmod(0o755)
    (tmp_path / "VS_MODELS_DIR" / stt.MODEL).mkdir(parents=True)
    (tmp_path / "VS_MODELS_DIR" / stt.MODEL / ".complete").touch()
    env = dict(os.environ, VS_PORT=str(port), VS_NO_BROWSER="1", VS_ENGINE_DEBUG="1", HOME=str(tmp_path),
               TMPDIR=str(tmp), VS_FFMPEG=str(ffmpeg),
               **{k: str(tmp_path / k) for k in ("VS_MODELS_DIR", "VS_VOICES_DIR", "VS_RENDERS_DIR", "VS_TRASH_DIR")})
    env.pop("VS_PARENT_PID", None)
    p = subprocess.Popen([sys.executable, "-c", "from voicestudio_engine.server import main; main()"], env=env,
                         start_new_session=True)  # its group: the stand-in ffmpeg goes with it below
    try:
        assert wait_for(lambda: answers(base), 30)
        with urllib.request.urlopen(urllib.request.Request(  # back once the stream's headers are: it is open
                f"{base}{path}", body, {"Origin": base, **headers})):
            p.send_signal(sig)
            p.wait(5)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()
    assert list(tmp.rglob("upload")) == []


def test_parent_watch_stops_the_server():
    ppids, sleeps, exits = iter([4242, 4242, 1]), [], []
    srv = types.SimpleNamespace(should_exit=False)
    server.watch_parent(lambda: next(ppids), 4242, srv, sleeps.append, exit=exits.append)
    assert srv.should_exit and sleeps == [1, 1, 10] and exits == [0]


def test_no_parent_pid_no_watch(launch, monkeypatch):
    watched = []
    monkeypatch.setattr(server, "watch_parent", lambda getppid, parent, srv: watched.append(parent))
    monkeypatch.setenv("VS_NO_BROWSER", "1")
    for value in (None, "", "abc"):
        if value is None:
            monkeypatch.delenv("VS_PARENT_PID", raising=False)
        else:
            monkeypatch.setenv("VS_PARENT_PID", value)
        server.main()
    time.sleep(0.2)
    assert watched == []
    monkeypatch.setenv("VS_PARENT_PID", "4242")  # the app's pid: the watch starts
    server.main()
    assert wait_for(lambda: watched) and watched == [4242]


@pytest.mark.parametrize("path", ["/", "/static/app.js"])
def test_page_and_scripts_are_always_revalidated(client, path):
    # Without it Chrome kept running a stale app.js after an update
    assert client.get(path).headers["cache-control"] == "no-cache"


def test_importing_the_server_loads_no_model_library():
    # Dub's translator imports torch and transformers at its top: only its stage may import it
    code = ("import sys, voicestudio_engine.server; "
            "print(sorted(m for m in ('torch', 'transformers', 'perth') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"
