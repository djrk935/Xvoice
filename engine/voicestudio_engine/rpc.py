"""Line-delimited JSON-RPC over stdin/stdout. See the plan's Task 1 for the wire format."""
import json
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

HANDLERS = {}
_out = sys.stdout
_out_lock = threading.Lock()


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def register(name):
    def deco(fn):
        HANDLERS[name] = fn
        return fn
    return deco


def send(msg):
    with _out_lock:
        _out.write(json.dumps(msg) + "\n")
        _out.flush()


def handle(req, send=send, cancelled=lambda: False):
    rid = req.get("id")
    fn = HANDLERS.get(req.get("method"))
    if fn is None:
        return send({"id": rid, "error": {"code": "unknown_method", "message": str(req.get("method"))}})

    def emit(fraction, message=""):
        """emit(fraction, message) sends a progress event; emit({"event": ..., ...}) sends that event as it is."""
        send({**fraction, "id": rid} if isinstance(fraction, dict) else
             {"event": "progress", "id": rid, "fraction": fraction, "message": message})
    emit.cancelled = cancelled  # true once nobody waits for the result (the page was closed); handlers may ignore it

    try:
        send({"id": rid, "result": fn(req.get("params") or {}, emit)})
    except RpcError as e:
        send({"id": rid, "error": {"code": e.code, "message": str(e)}})
    except Exception as e:
        traceback.print_exc()
        send({"id": rid, "error": {"code": "internal", "message": str(e)}})


def serve(stdin=sys.stdin):
    sys.stdout = sys.stderr  # a stray print() from any library must never corrupt the protocol
    pool = ThreadPoolExecutor(max_workers=8)  # so a long download never blocks ping
    for line in stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            send({"id": None, "error": {"code": "bad_params", "message": "malformed request"}})
            continue
        pool.submit(handle, req)
