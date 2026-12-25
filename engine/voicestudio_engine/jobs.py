"""A feature's background jobs: one folder each, <VS_RENDERS_DIR>/<subfolder>/<uuid>/, holding a JSON state file the
page polls, so a reload picks a job back up. A job runs in a daemon thread with a cancel event, reads as interrupted
once the engine that ran it stopped, and goes to the trash when deleted (by its own thread if still running) or after
7 days at server start. Analyze & Clone, the Voice Changer and Design each make one Jobs; Dub runs its job as
stages (run_stages) that a restarted engine resumes from the first one not done."""
import json
import os
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import library, narrate
from .rpc import RpcError


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Paused(Exception):
    """Raised by a job's work to leave the job in `status` (e.g. "review"), with no error; resume() goes on."""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


@dataclass(frozen=True)
class Stage:
    """One step of a staged job. done(folder, state) looks only at final file names and state fields written after
    them, so a half-written result never counts; run(folder, state, progress, cancelled) makes the result."""
    name: str
    share: float  # of the overall progress
    done: Callable[[Path, dict], bool]
    run: Callable[[Path, dict, Callable[[float], None], Callable[[], bool]], None]


def _requeued(state):
    return {k: v for k, v in state.items() if k not in ("error", "quit")} | {"status": "queued", "waiting": None}


class Jobs:
    def __init__(self, subfolder, state_file, kind, not_found, interrupted, lost, busy, after=None):
        """`kind` names a trashed folder (<kind>-<id>); `lost` = glob patterns of the files a stopped job loses (a
        plain name matches itself); `busy` answers a start while the folder's thread runs; after() runs in the job's
        thread once it has stopped, its exception gone."""
        self.subfolder, self.state_file, self.kind, self.lost = subfolder, state_file, kind, lost
        self.not_found, self.interrupted, self.busy, self.after = not_found, interrupted, busy, after
        self._lock = threading.Lock()  # the state file: each change is read, changed, written whole; _live, _doomed
        self._live = {}  # id of a job whose thread is alive -> its cancel event
        self._doomed = set()  # ids deleted while running: their thread moves them to the trash when it stops
        # set by an engine alone on these folders before it listens, until resume_interrupted has run: meanwhile a job
        # it stopped reads as stored, so a page asking then keeps following one about to go on
        self.resuming = False

    def root(self):
        return narrate.renders_dir() / self.subfolder

    def new_folder(self):
        folder = self.root() / str(uuid.uuid4())
        folder.mkdir(parents=True)
        return folder

    def _stored(self, folder):
        return json.loads((folder / self.state_file).read_text("utf-8"))

    def read(self, folder):
        state = self._stored(folder)
        if state["status"] in ("queued", "running") and folder.name not in self._live and not self.resuming:
            state.update(status="error", error={"code": "interrupted", "message": self.interrupted})  # stopped mid-job
        return state

    def find(self, jid):
        """(folder, state) of a canonical UUID whose folder holds a readable state file; not_found otherwise."""
        if isinstance(jid, str) and library.UUID_RE.fullmatch(jid):  # blocks "../x" and upper-case aliases
            try:
                return self.root() / jid, self.read(self.root() / jid)
            except (OSError, ValueError, KeyError):
                pass
        raise RpcError("not_found", self.not_found)

    def write(self, folder, state):
        tmp = folder / f"{self.state_file}.tmp"
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, folder / self.state_file)

    def update(self, folder, **changes):
        with self._lock:
            state = self._stored(folder)
            state.update(changes)
            self.write(folder, state)
        return state

    def start(self, folder, state, work):
        """Writes `state` as the job's whole state and runs work(folder, cancel_event) in a daemon thread; returns the
        id. A finished job's folder can start again. work sets "done" itself; Jobs records how it stopped otherwise."""
        return self._launch(folder, lambda: state, work)

    def resume(self, folder, work):
        """Starts a stopped job again from its own stored state, queued and without its error: run_stages goes on
        from the first stage not done. The state is read under the lock its write takes, so no change is lost."""
        return self._launch(folder, lambda: _requeued(self._stored(folder)), work)

    def resume_interrupted(self, work, limit=2):
        """At server start, by an engine alone on these folders: every job the engine stopped while it was queued or
        running starts again, oldest first. One that was running a stage (not waiting its turn, not stopped by a
        normal quit) adds 1 to `restarts`; once that would pass `limit` since its last finished stage, it stays, read
        as interrupted: a job that brings the engine down must not do so at every start."""
        d, found, resumed = self.root(), [], []
        try:
            for folder in d.iterdir() if d.is_dir() else []:
                if library.UUID_RE.fullmatch(folder.name) and folder.name not in self._live:
                    try:
                        state = self._stored(folder)
                        if state["status"] in ("queued", "running"):
                            found.append((str(state.get("created_at", "")), folder, state))
                    except (OSError, ValueError, KeyError) as e:  # as trash_old: start anyway
                        print(f"Voice Studio: could not resume {folder}: {e}", file=sys.stderr)
            for _, folder, state in sorted(found, key=lambda f: f[0]):
                crashed = state["status"] == "running" and not state.get("waiting") and not state.get("quit")
                restarts = state.get("restarts", 0) + crashed
                if restarts <= limit:
                    try:
                        resumed.append(self.start(folder, _requeued(state) | {"restarts": restarts}, work))
                    except (OSError, RpcError) as e:
                        print(f"Voice Studio: could not resume {folder}: {e}", file=sys.stderr)
        finally:
            self.resuming = False
        return resumed

    def quit(self):
        """At a normal stop of the engine: each job still running is marked, so the next start resumes it without
        counting a crash."""
        with self._lock:
            live = list(self._live)
        for name in live:
            self._finish(self.root() / name, quit=True)

    def run_stages(self, folder, stages, cancelled, cancelled_error):
        """Runs, from the job's thread, each stage whose result isn't there yet, in order, then marks the job done.
        A stage gets the stored state as it is when the stage starts and progress(f), its own fraction done, which
        raises cancelled_error() once cancelled and writes the overall progress at most twice a second."""
        before = 0.0  # the shares of the stages before this one
        for stage in stages:
            if not stage.done(folder, self._stored(folder)):
                last = [0.0]

                def progress(fraction, stage=stage, before=before, last=last):
                    if cancelled():
                        raise cancelled_error()
                    now = time.monotonic()
                    if fraction in (0, 1) or now - last[0] >= 0.5:
                        last[0] = now
                        self.update(folder, progress=round(min(1.0, before + stage.share * fraction), 4))
                self.update(folder, stage=stage.name, progress=round(before, 4))
                stage.run(folder, self._stored(folder), progress, cancelled)
                self.update(folder, restarts=0)  # a crash from here on starts a fresh count
            before += stage.share
        self.update(folder, status="done", progress=1.0, waiting=None)

    def _launch(self, folder, state, work):
        """start() with the state made by state(), under the lock."""
        cancel = threading.Event()
        with self._lock:
            if folder.name in self._live:
                raise RpcError("busy", self.busy)
            if not folder.is_dir():  # a restart of a job deleted since the caller found it
                raise RpcError("not_found", self.not_found)
            self._live[folder.name] = cancel  # first: until then a queued job reads as interrupted
            try:
                self.write(folder, state())
                threading.Thread(target=self._worker, args=(folder, cancel, work), daemon=True).start()
            except BaseException:  # e.g. the disk is full: the caller removes a new folder
                del self._live[folder.name]
                raise
        return folder.name

    def _worker(self, folder, cancel, work):
        end = {}
        try:
            work(folder, cancel)
        except Paused as e:
            end = {"status": e.status, "waiting": None}
        except RpcError as e:
            end = {"status": "cancelled"} if e.code == "cancelled" else {
                "status": "error", "error": {"code": e.code, "message": str(e)}}
        except Exception as e:
            traceback.print_exc()
            end = {"status": "error", "error": {"code": "internal", "message": str(e)}}
        finally:
            for name in self.lost:  # before the status: a page that reads the job as stopped never finds them
                for path in folder.glob(name):
                    path.unlink(missing_ok=True)
            if end:
                self._finish(folder, **end)
            with self._lock:
                del self._live[folder.name]
                doomed = folder.name in self._doomed
                self._doomed.discard(folder.name)
                if doomed:
                    narrate._trash(folder, self.kind)
            if self.after:
                self.after()

    def _finish(self, folder, **changes):
        try:
            self.update(folder, **changes)
        except OSError:
            pass

    def cancel(self, jid):
        folder, _ = self.find(jid)
        with self._lock:
            if folder.name in self._live:
                self._live[folder.name].set()

    def delete(self, jid):
        folder, _ = self.find(jid)
        with self._lock:
            if not folder.is_dir():  # another delete moved it since find()
                raise RpcError("not_found", self.not_found)
            if folder.name in self._live:  # its thread moves it once stopped: never while it writes there
                self._live[folder.name].set()
                self._doomed.add(folder.name)
            else:
                narrate._trash(folder, self.kind)

    def list(self, fields):
        """`fields` (created_at among them) of every readable job, newest first."""
        d = self.root()
        found = []
        with self._lock:
            doomed = set(self._doomed)  # deleted while running: in the trash as soon as its thread stops
        for folder in d.iterdir() if d.is_dir() else []:
            if library.UUID_RE.fullmatch(folder.name) and folder.name not in doomed:
                try:
                    state = self.read(folder)
                except (OSError, ValueError, KeyError):
                    continue
                found.append({k: state.get(k) for k in fields})
        return sorted(found, key=lambda a: a["created_at"], reverse=True)

    def trash_old(self, days=7):
        """At server start, by an engine alone on these folders (server.main makes sure): jobs older than `days` days
        go to the trash, as do folders an upload left without a state file (the engine stopped mid-upload). A job the
        engine stopped loses its `lost` files; the rest stays (read as interrupted, trashed from the page or after
        `days`)."""
        d = self.root()
        if not d.is_dir():
            return
        narrate.trash_old(days, d, self.kind)  # first: the clean-up below makes a folder look new
        for folder in d.iterdir():
            if not (library.UUID_RE.fullmatch(folder.name) and folder.is_dir()):
                continue
            try:
                if not (folder / self.state_file).is_file():
                    narrate._trash(folder, self.kind)
                else:
                    for name in self.lost:
                        for path in folder.glob(name):
                            path.unlink(missing_ok=True)
            except OSError as e:  # as narrate.trash_old: start anyway, try again next time
                print(f"Voice Studio: could not clean up {folder}: {e}", file=sys.stderr)
