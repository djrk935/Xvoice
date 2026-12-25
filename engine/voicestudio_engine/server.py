"""Localhost web server: the browser UI talks to the engine through here. See the plan's "API contract"."""
import asyncio
import fcntl
import io
import json
import os
import shutil
import tempfile
import threading
import time
import traceback
import wave
import webbrowser
from pathlib import Path
from urllib.parse import quote

import numpy as np
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect

from . import __version__, analyze, changer, clone, design, dub, models, narrate, rpc, stt
from .rpc import RpcError

WEB_DIR = Path(__file__).parent / "web"
MAX_UPLOAD = 500 * 1024 * 1024
MAX_STT = 50 * 1024 * 1024
MAX_CONSENT = 10 * 1024 * 1024
MAX_ANALYZE = 4 * 1024 ** 3


@rpc.register("ping")
def ping(params, emit):
    return {"version": __version__}


def _error(code, message, status):
    return JSONResponse({"error": {"code": code, "message": message}}, status)


def _busy():
    return _error("busy", "A file is being transcribed or analyzed. Try again when it finishes.", 409)


# media-src blob: lets Transcribe play the file the user chose from its object URL
NO_FRAMING = [(b"x-frame-options", b"DENY"),
              (b"content-security-policy",
               b"default-src 'self'; img-src 'self' data:; media-src 'self' blob:; frame-ancestors 'none'")]
NO_CACHE = (b"cache-control", b"no-cache")  # always revalidate, so an update never leaves a stale app.js running


class Guard:
    """403 unless Host is ours (blocks DNS rebinding) and, for non-GET, Origin is ours (blocks other sites).
    No response may be framed: clicks inside a framed page carry our own Origin (clickjacking)."""

    def __init__(self, app, port):
        self.app = app
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{h}" for h in self.hosts}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            inner = send

            async def send(message):
                if message["type"] == "http.response.start":
                    message["headers"] = [*message.get("headers", []), *NO_FRAMING, NO_CACHE]
                await inner(message)

            headers = Headers(scope=scope)
            if headers.get("host") not in self.hosts or (
                    scope["method"] != "GET" and headers.get("origin") not in self.origins):
                return await _error("forbidden", "request not from Voice Studio", 403)(scope, receive, send)
        await self.app(scope, receive, send)


class _Lines(StreamingResponse):
    """NDJSON response whose on_close runs however it ends: finished, or the client left (even before line one)."""

    def __init__(self, lines, on_close):
        super().__init__(lines, media_type="application/x-ndjson")
        self.on_close = on_close

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.on_close()


def _ndjson(run, on_close=lambda: None):
    """Starts run(send) in its own thread; streams each message it sends as one line, up to the first that is
    not an event (the final result or error)."""
    loop = asyncio.get_running_loop()
    lines = asyncio.Queue()

    def send(msg):
        msg.pop("id", None)
        loop.call_soon_threadsafe(lines.put_nowait, msg)

    threading.Thread(target=run, args=(send,), daemon=True).start()

    async def stream():
        while True:
            msg = await lines.get()
            yield json.dumps(msg) + "\n"
            if "event" not in msg:
                return

    return _Lines(stream(), on_close)


async def _receive_file(request, dest, limit=None, too_large="That file is over 500 MB."):
    """Streams a multipart form's `file` part into `dest`; other fields are kept in memory (64 KB each).
    Returns the text fields, plus the file's own name as "filename", or an error response (400 bad form or a client
    gone mid-upload, 413 over `limit` bytes, MAX_UPLOAD if None)."""
    bad = _error("bad_params", "expected a form with a file", 400)
    ctype, opts = parse_options_header(request.headers.get("content-type"))
    if ctype != b"multipart/form-data" or not opts.get(b"boundary"):
        return bad
    fields, part, complete = {}, {}, []
    hname, hvalue = bytearray(), bytearray()

    def on_header_end():
        part[bytes(hname).lower()] = bytes(hvalue).strip()
        hname.clear()
        hvalue.clear()

    def on_headers_finished():
        _, disp = parse_options_header(part.get(b"content-disposition"))
        part["name"] = disp.get(b"name", b"").decode()
        part["sink"] = out if part["name"] == "file" and b"filename" in disp and not complete else io.BytesIO()
        if part["sink"] is out:
            fields["filename"] = disp[b"filename"].decode(errors="replace")

    def on_part_data(data, start, end):
        part["sink"].write(data[start:end])
        if part["sink"] is not out and part["sink"].tell() > 65536:
            raise ValueError("form field too large")

    def on_part_end():
        if part["sink"] is out:
            complete.append(True)
        else:
            fields[part["name"]] = part["sink"].getvalue().decode()

    # Our own handle, so it is closed on every path (413, disconnect, bad form); an open handle
    # would keep the deleted file's bytes on disk.
    with open(dest, "wb") as out:
        try:
            parser = MultipartParser(opts[b"boundary"], {
                "on_part_begin": part.clear, "on_header_field": lambda d, s, e: hname.extend(d[s:e]),
                "on_header_value": lambda d, s, e: hvalue.extend(d[s:e]), "on_header_end": on_header_end,
                "on_headers_finished": on_headers_finished, "on_part_data": on_part_data,
                "on_part_end": on_part_end})
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > (limit or MAX_UPLOAD):
                    return _error("file_too_large", too_large, 413)
                parser.write(chunk)
            parser.finalize()
        except (ValueError, ClientDisconnect):  # raised, a cancelled upload is logged as an error with its traceback
            return bad
    return fields if complete else bad  # no file part, or the body ended inside it


def create_app(port):
    if os.environ.get("VS_ENGINE_DEBUG") == "1":
        from . import debug  # noqa: F401
    web = WEB_DIR
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Guard, port=port)

    @app.post("/api/rpc")
    async def call(request: Request):
        try:
            req = await request.json()
            if not (isinstance(req, dict) and isinstance(req.get("method"), str)
                    and isinstance(req.get("params") or {}, dict)):
                raise ValueError
        except ValueError:
            return _ndjson(lambda send: send({"error": {"code": "bad_params", "message": "malformed request"}}))
        # A closed tab never stops a handler by force (a download must not be abandoned half-way); a handler may
        # check emit.cancelled() and stop early (narrate.create, after the paragraph it is on).
        gone = threading.Event()
        return _ndjson(lambda send: rpc.handle(req, send=send, cancelled=gone.is_set), on_close=gone.set)

    @app.post("/api/voices")
    async def import_voice(request: Request):
        from . import library
        with tempfile.TemporaryDirectory() as tmp:  # removed whatever happens below
            src = Path(tmp) / "upload"
            fields = await _receive_file(request, src)
            if isinstance(fields, JSONResponse):
                return fields
            languages = [s.strip() for s in fields.get("languages", "").split(",") if s.strip()]
            try:
                voice = await run_in_threadpool(library.import_voice, src, fields.get("name", ""), languages,
                                                fields.get("consent") == "true")
            except RpcError as e:
                return _error(e.code, str(e), 400)
        return JSONResponse(voice, 201)

    file_jobs = []  # one entry per /api/transcribe from upload done to transcription over (waiting included)

    @app.post("/api/transcribe")
    async def transcribe_file(request: Request):
        tmp = tempfile.mkdtemp()
        src, started = Path(tmp) / "upload", False
        try:
            fields = await _receive_file(request, src)
            if isinstance(fields, JSONResponse):
                return fields
            cancel = threading.Event()

            def run(send):
                try:
                    msg = {"result": stt.transcribe(
                        src, fields.get("language") or "auto", cancelled=cancel.is_set,
                        progress=lambda f, m: send({"event": "progress", "fraction": f, "message": m}))}
                except RpcError as e:
                    msg = {"error": {"code": e.code, "message": str(e)}}
                except Exception as e:
                    traceback.print_exc()
                    msg = {"error": {"code": "internal", "message": str(e)}}
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)  # before the final line, so it is gone once it arrives
                    file_jobs.pop()
                send(msg)

            file_jobs.append(True)
            # Unlike /api/rpc downloads, a closed tab stops the work: nobody is left to read the transcript.
            response, started = _ndjson(run, on_close=cancel.set), True
            return response
        finally:
            if not started:
                shutil.rmtree(tmp, ignore_errors=True)

    @app.post("/api/stt")
    async def dictate(request: Request, language: str = "auto"):
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_STT:
                return _error("file_too_large", "That recording is over 50 MB.", 413)
        try:
            with wave.open(io.BytesIO(body)) as w:
                if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, 16000):
                    raise wave.Error
                pcm = w.readframes(w.getnframes())
        except (wave.Error, EOFError):
            return _error("bad_audio", "Send 16-bit PCM mono WAV at 16 kHz.", 400)
        # never queue dictation behind a long file or an analysis; another dictation clip is short, so wait for it
        if file_jobs or models.analyzing.locked():
            return _busy()
        audio = np.frombuffer(pcm[:len(pcm) // 2 * 2], "<i2").astype(np.float32) / 32768
        try:
            r = await run_in_threadpool(stt.transcribe, audio, language)
        except RpcError as e:
            return _error(e.code, str(e), 400)
        return {"text": r["text"], "language": r["language"], "duration_s": r["duration_s"]}

    @app.post("/api/clone/consent")
    async def clone_consent(request: Request, token: str = ""):
        try:
            clone.check(token)  # before reading the body
        except RpcError as e:
            return _error(e.code, str(e), 400)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_CONSENT:
                return _error("file_too_large", "That recording is over 10 MB.", 413)
        if body[:4] != b"RIFF" or body[8:12] != b"WAVE":  # ffmpeg then reads it as a WAV, never as a playlist
            return _error("bad_audio", "Send the recording as a WAV file.", 400)
        if file_jobs or models.analyzing.locked():  # as for dictation: never queue behind a long file
            return _busy()
        with tempfile.TemporaryDirectory() as tmp:  # removed whatever happens below
            src = Path(tmp) / "consent.wav"
            src.write_bytes(body)
            try:
                heard = (await run_in_threadpool(stt.transcribe, src, "en"))["text"]
                consent_id = clone.accept(token, heard, bytes(body))
            except RpcError as e:
                return _error(e.code, str(e), 400)
        return {"ok": True, "consent_id": consent_id, "heard": heard} if consent_id else {"ok": False, "heard": heard}

    @app.post("/api/clone/voice")
    async def clone_voice(request: Request):
        from . import library
        with tempfile.TemporaryDirectory() as tmp:  # removed whatever happens below
            src = Path(tmp) / "upload"
            fields = await _receive_file(request, src)
            if isinstance(fields, JSONResponse):
                return fields
            languages = [s.strip() for s in fields.get("languages", "").split(",") if s.strip()]
            try:
                with clone.consent(fields.get("consent_id")) as (record, recording):  # used up only if saved
                    voice = await run_in_threadpool(library.import_voice, src, fields.get("name", ""), languages,
                                                    record, "recorded", recording)
            except RpcError as e:
                return _error(e.code, str(e), 400)
        return JSONResponse(voice, 201)

    @app.post("/api/analyze")
    async def analyze_file(request: Request):
        missing = analyze.missing()
        if missing:  # before a byte of a 4 GB upload is read
            names = " and ".join(filter(None, [", ".join(missing[:-1]), missing[-1]]))
            return _error("model_missing", f"Download {names} in Models first.", 409)
        folder = analyze.new_folder()
        try:
            fields = await _receive_file(request, folder / "upload", MAX_ANALYZE, "That file is over 4 GB.")
            if isinstance(fields, JSONResponse):
                shutil.rmtree(folder, ignore_errors=True)
                return fields
            aid = analyze.start(folder, fields.get("filename"))
        except BaseException:  # the page left mid-upload, or the job couldn't be recorded (a full disk)
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return JSONResponse({"id": aid}, 201)

    @app.post("/api/analyze/{analysis_id}/save")
    async def save_analyzed_voice(analysis_id: str, request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return _error("bad_params", "expected a JSON object", 400)
        try:
            voice = await run_in_threadpool(analyze.save, analysis_id, body.get("name"), body.get("languages"),
                                            body.get("consent"), body.get("speaker"), body.get("units"))
        except RpcError as e:
            return _error(e.code, str(e), {"not_found": 404, "not_ready": 409, "pick_changed": 409}.get(e.code, 400))
        return JSONResponse(voice, 201)

    @app.get("/api/analyze/{analysis_id}/audio")
    def analysis_audio(analysis_id: str, start: str = "", end: str = ""):
        try:
            return Response(analyze.audio(analysis_id, start, end), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/analyze/{analysis_id}/pick.wav")
    def analysis_pick(analysis_id: str):
        try:
            return FileResponse(analyze.pick_path(analysis_id), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/analyze/{analysis_id}/transcript")
    def analysis_transcript(analysis_id: str, format: str = ""):
        try:
            text, name, plain = analyze.export_transcript(analysis_id, format)
        except RpcError as e:
            return _error(e.code, str(e), {"not_found": 404, "not_ready": 409}.get(e.code, 400))
        return Response(text, media_type=f"{analyze.EXPORTS[format][0]}; charset=utf-8", headers={
            "content-disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"})

    @app.post("/api/changer")
    async def change_voice(request: Request):
        missing = changer.missing(False)
        if missing:  # before a byte of the upload is read; Kim, needed only with removal on, once its field is read
            names = " and ".join(filter(None, [", ".join(missing[:-1]), missing[-1]]))
            return _error("model_missing", f"Download {names} in Models first.", 409)
        folder = changer.new_folder()
        try:
            fields = await _receive_file(request, folder / "upload")
            if isinstance(fields, JSONResponse):
                shutil.rmtree(folder, ignore_errors=True)
                return fields
            try:
                cid = changer.start(folder, fields.get("filename"), fields.get("voice_id"),
                                    {"1": True, "0": False}.get(fields.get("remove_noise", "1")))
            except RpcError as e:
                shutil.rmtree(folder, ignore_errors=True)
                return _error(e.code, str(e), {"not_found": 404, "model_missing": 409}.get(e.code, 400))
        except BaseException:  # the page left mid-upload, or the job couldn't be recorded (a full disk)
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return JSONResponse({"id": cid}, 201)

    @app.get("/api/changer/{conversion_id}/input.wav")
    def conversion_input(conversion_id: str):
        try:
            return FileResponse(changer.input_path(conversion_id), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/changer/{conversion_id}/out.wav")
    def conversion_output(conversion_id: str):
        try:
            return FileResponse(changer.out_path(conversion_id), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/changer/{conversion_id}/export")
    async def export_conversion(conversion_id: str, format: str = ""):
        try:
            data, name, plain = await run_in_threadpool(changer.export, conversion_id, format)
        except RpcError as e:
            return _error(e.code, str(e), {"not_found": 404, "not_ready": 409}.get(e.code, 400))
        return Response(data, media_type=narrate.FORMATS[format][0], headers={
            "content-disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"})

    @app.post("/api/dub")
    async def dub_file(request: Request, target: str = "", spoken: str = "", review: str = "1", consent: str = ""):
        try:
            # before a byte of the body is read; off the event loop: Whisper's language table loads on first use
            target, spoken, review = await run_in_threadpool(dub.check, target, spoken, review, consent)
        except RpcError as e:
            return _error(e.code, str(e), 409 if e.code == "model_missing" else 400)
        folder = dub.new_folder()
        try:
            fields = await _receive_file(request, folder / "upload", MAX_ANALYZE, "That file is over 4 GB.")
            if isinstance(fields, JSONResponse):
                shutil.rmtree(folder, ignore_errors=True)
                return fields
            did = dub.start(folder, fields.get("filename"), target, spoken, review)
        except BaseException:  # the page left mid-upload, or the job couldn't be recorded (a full disk)
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return JSONResponse({"id": did}, 201)

    @app.get("/api/dub/{dub_id}/input.wav")
    def dub_input(dub_id: str):
        try:
            return FileResponse(dub.input_path(dub_id), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/dub/{dub_id}/audio")
    def dub_audio(dub_id: str, start: str = "", end: str = ""):
        try:
            return Response(dub.audio(dub_id, start, end), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/dub/{dub_id}/ref/{k}.wav")
    def dub_reference(dub_id: str, k: str):
        try:
            return FileResponse(dub.ref_path(dub_id, k), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/dub/{dub_id}/line/{n}.wav")
    def dub_line(dub_id: str, n: str):
        try:
            return FileResponse(dub.line_path(dub_id, n), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/dub/{dub_id}/result")
    def dub_result(dub_id: str):
        try:
            path, media = dub.result_path(dub_id)
        except RpcError as e:
            return _error("not_found", str(e), 404)
        return FileResponse(path, media_type=media)

    @app.get("/api/dub/{dub_id}/export")
    async def export_dub(dub_id: str, format: str = ""):
        try:
            path, media, name, plain, tmp = await run_in_threadpool(dub.export, dub_id, format)
        except RpcError as e:
            return _error(e.code, str(e), {"not_found": 404, "not_ready": 409}.get(e.code, 400))
        # a file, sent with Range support: a dub's MP4 can be gigabytes; a made export's folder goes once it is sent
        return FileResponse(path, media_type=media,
                            background=BackgroundTask(shutil.rmtree, tmp, ignore_errors=True) if tmp else None,
                            headers={"content-disposition": f"attachment; filename=\"{plain}\"; "
                                                            f"filename*=UTF-8''{quote(name, safe='')}"})

    @app.get("/api/dub/{dub_id}/subtitles")
    def dub_subtitles(dub_id: str, format: str = ""):
        try:
            text, name, plain = dub.subtitles(dub_id, format)
        except RpcError as e:
            return _error(e.code, str(e), {"not_found": 404, "not_ready": 409}.get(e.code, 400))
        return Response(text, media_type=f"{analyze.EXPORTS[format][0]}; charset=utf-8", headers={
            "content-disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"})

    @app.get("/api/design/{design_id}/candidate/{n}.wav")
    def design_candidate(design_id: str, n: str):
        try:
            return FileResponse(design.candidate_path(design_id, n), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/narrations/{narration_id}/p/{index}.wav")
    def narration_paragraph(narration_id: str, index: str):
        try:
            return FileResponse(narrate.paragraph_path(narration_id, index), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/api/narrations/{narration_id}/export")
    async def export_narration(narration_id: str, format: str = ""):
        try:
            data, name, plain = await run_in_threadpool(narrate.export, narration_id, format)
        except RpcError as e:
            return _error(e.code, str(e), {"not_found": 404, "not_ready": 409}.get(e.code, 400))
        # the ASCII name for old clients, the real one (RFC 6266); neither holds a quote or a control character
        return Response(data, media_type=narrate.FORMATS[format][0], headers={
            "content-disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"})

    @app.get("/api/voices/{voice_id}/audio")
    def voice_audio(voice_id: str):
        from . import library
        try:
            return FileResponse(library.reference_path(voice_id), media_type="audio/wav")
        except RpcError as e:
            return _error("not_found", str(e), 404)

    @app.get("/")
    def index():
        return FileResponse(web / "index.html")

    app.mount("/static", StaticFiles(directory=web, check_dir=False), name="static")
    return app


def watch_parent(getppid, parent, server, sleep=time.sleep, exit=os._exit):
    # macOS has no parent-death signal: an app killed by force would leave its engine running with models loaded
    while getppid() == parent:
        sleep(1)
    server.should_exit = True
    sleep(10)
    exit(0)  # only reached when the graceful stop hangs


def main():
    support = Path.home() / "Library" / "Application Support" / "VoiceStudio"
    for var, default in (("VS_MODELS_DIR", support / "models"), ("VS_VOICES_DIR", support / "voices"),
                         ("VS_RENDERS_DIR", support / "renders")):
        os.environ[var] = os.environ.get(var) or str(default)
        Path(os.environ[var]).mkdir(parents=True, exist_ok=True)
    # Each engine holds a shared lock on its folders while it runs; only an engine alone there cleans up, so a
    # second start (which then fails to bind the port) never takes a running job's files for crash leftovers.
    # shortcut: the stdio engine (__main__) takes no lock; give it one if it ever runs beside a server
    lock, alone = open(Path(os.environ["VS_RENDERS_DIR"]) / ".engine.lock", "a"), False
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        pass
    else:
        alone = True
        narrate.trash_old()
        analyze.trash_old()
        changer.trash_old()
        design.trash_old()
        dub.trash_old()
    fcntl.flock(lock, fcntl.LOCK_SH)
    os.environ["HF_HUB_OFFLINE"] = "1"  # before any model library is imported
    from . import library, models  # noqa: F401  (register their RPC methods)

    port = int(os.environ.get("VS_PORT") or 8765)
    server = uvicorn.Server(uvicorn.Config(create_app(port), host="127.0.0.1", port=port))
    if os.environ.get("VS_NO_BROWSER") != "1":
        def open_when_up():
            while not server.started:
                time.sleep(0.1)
            webbrowser.open(f"http://127.0.0.1:{port}")
        threading.Thread(target=open_when_up, daemon=True).start()
    parent = os.environ.get("VS_PARENT_PID", "")
    if parent.isdigit():  # set by the Mac app; a terminal engine has none
        threading.Thread(target=watch_parent, args=(os.getppid, int(parent), server), daemon=True).start()
    if alone:  # once listening (after HF_HUB_OFFLINE): a start that can't bind its port never spends a restart
        def resume_when_up():
            while not server.started:
                time.sleep(0.1)
            dub.resume_interrupted()
        dub._jobs.resuming = True  # until then, a dub about to go on is not reported interrupted
        threading.Thread(target=resume_when_up, daemon=True).start()
    server.run()
    dub._jobs.quit()  # a normal stop (Quit, ^C, the app gone): the next start counts no crash for the running dub
