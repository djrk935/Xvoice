import json, os, subprocess, sys
import pytest


class Engine:
    """The engine as a subprocess speaking line-delimited JSON."""

    def __init__(self, models_dir):
        env = dict(os.environ, VS_MODELS_DIR=str(models_dir), VS_ENGINE_DEBUG="1")
        self.p = subprocess.Popen([sys.executable, "-m", "voicestudio_engine"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, env=env)

    def send_raw(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()

    def call(self, rid, method, params=None):
        """Returns (response, events) for request id `rid`."""
        self.send_raw(json.dumps({"id": rid, "method": method, "params": params or {}}))
        return self.read_until(rid)

    def read_until(self, rid):
        events = []
        while True:
            msg = json.loads(self.p.stdout.readline())
            if msg.get("event"):
                events.append(msg)
            elif msg.get("id") == rid:
                return msg, events


@pytest.fixture
def engine(tmp_path):
    e = Engine(tmp_path / "models")
    yield e
    e.p.kill()
