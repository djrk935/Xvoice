import gc, json, os, threading, time, uuid, weakref

import pytest

from voicestudio_engine import jobs, rpc


def wait_for(cond, seconds=10):
    deadline = time.time() + seconds
    while not cond() and time.time() < deadline:
        time.sleep(0.02)
    return cond()


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setenv("VS_RENDERS_DIR", str(tmp_path / "renders"))
    monkeypatch.setenv("VS_TRASH_DIR", str(tmp_path / "trash"))
    j = jobs.Jobs("conversions", "job.json", "conversion", "No such conversion.",
                  "Voice Studio was closed while this ran. Convert it again.", ("upload",),
                  "This conversion is still running.")
    yield j
    for cancel in list(j._live.values()):  # no job outlives its test
        cancel.set()
    assert wait_for(lambda: not j._live)


def queued(folder):
    return {"id": folder.name, "created_at": jobs.now(), "status": "queued"}


def gated(box):
    """(work, inside, release): work runs, signals `inside`, and is done once released (cancelled before)."""
    inside, release = threading.Event(), threading.Event()

    def work(folder, cancel):
        box.update(folder, status="running")
        inside.set()
        while not release.wait(0.02):
            if cancel.is_set():
                raise rpc.RpcError("cancelled", "Conversion cancelled.")
        box.update(folder, status="done")
    return work, inside, release


def finished(box, jid):
    assert wait_for(lambda: jid not in box._live)
    return box.find(jid)[1]


def test_a_job_runs_its_work_in_a_thread_then_loses_only_its_lost_files(box):
    seen, afters = [], []
    folder = box.new_folder()
    box.after = lambda: afters.append(box.read(folder)["status"])

    def work(folder, cancel):
        seen.append((box.read(folder)["status"], cancel.is_set()))
        box.update(folder, status="done")
    for name in ("upload", "input.wav"):
        (folder / name).write_bytes(b"x")
    jid = box.start(folder, queued(folder), work)
    assert jid == folder.name and folder.parent == box.root()
    assert finished(box, jid)["status"] == "done"
    assert seen == [("queued", False)]  # live before its state is written: never read as interrupted
    assert sorted(p.name for p in folder.iterdir()) == ["input.wav", "job.json"]
    assert wait_for(lambda: afters) and afters == ["done"]


@pytest.mark.parametrize("raised, status, error", [
    (rpc.RpcError("too_long", "Too long."), "error", {"code": "too_long", "message": "Too long."}),
    (rpc.RpcError("cancelled", "Conversion cancelled."), "cancelled", None),
    (RuntimeError("the GPU said no"), "error", {"code": "internal", "message": "the GPU said no"}),
])
def test_how_a_job_stopped_is_recorded(box, raised, status, error):
    def work(folder, cancel):
        raise raised
    folder = box.new_folder()
    job = finished(box, box.start(folder, queued(folder), work))
    assert (job["status"], job.get("error")) == (status, error)


@pytest.mark.parametrize("stop, status", [
    (rpc.RpcError("unreadable_audio", "Unreadable."), "error"), (rpc.RpcError("cancelled", "Stopped."), "cancelled"),
    (RuntimeError("The GPU said no."), "error"), (jobs.Paused("review"), "review")],
    ids=["error", "cancelled", "crash", "paused"])
def test_a_stopped_job_loses_its_lost_files_before_it_reads_as_stopped(box, monkeypatch, stop, status):
    folder, seen, update = box.new_folder(), [], box.update
    (folder / "upload").write_bytes(b"x")

    def watched(f, **changes):
        seen.append((changes.get("status"), (f / "upload").exists()))
        return update(f, **changes)
    monkeypatch.setattr(box, "update", watched)

    def work(folder, cancel):
        raise stop
    finished(box, box.start(folder, queued(folder), work))
    assert seen == [(status, False)]  # a page that reads the job as stopped never finds its upload


def test_after_runs_once_the_job_has_let_go_of_what_its_work_held(box):
    held, seen = [type("Model", (), {})()], []
    alive = weakref.ref(held[0])
    box.after = lambda: seen.append(gc.collect() >= 0 and alive() is None)

    def work(folder, cancel):
        model = held.pop()  # from here only this frame (and so the traceback) holds it
        raise RuntimeError(f"{model} failed")
    folder = box.new_folder()
    finished(box, box.start(folder, queued(folder), work))
    assert wait_for(lambda: seen) and seen == [True]


def test_a_job_the_engine_stopped_reads_as_interrupted(box):
    folder = box.new_folder()
    (folder / "job.json").write_text(json.dumps(dict(queued(folder), status="running")))
    job = box.find(folder.name)[1]
    assert (job["status"], job["error"]["code"]) == ("error", "interrupted")
    assert job["error"]["message"] == "Voice Studio was closed while this ran. Convert it again."
    assert [j["status"] for j in box.list(("id", "created_at", "status"))] == ["error"]


@pytest.mark.parametrize("bad", ["../x", "nope", str(uuid.uuid4()), str(uuid.uuid4()).upper(), None, 3])
def test_unknown_or_malformed_ids_are_not_found(box, bad):
    for method in (box.find, box.cancel, box.delete):
        with pytest.raises(rpc.RpcError) as e:
            method(bad)
        assert (e.value.code, str(e.value)) == ("not_found", "No such conversion.")


def test_cancel_stops_a_running_job(box):
    work, inside, release = gated(box)
    folder = box.new_folder()
    jid = box.start(folder, queued(folder), work)
    assert inside.wait(5)
    box.cancel(jid)
    assert finished(box, jid)["status"] == "cancelled"


def test_delete_while_running_hides_it_then_its_thread_trashes_it(box, tmp_path):
    work, inside, release = gated(box)
    folder = box.new_folder()
    jid = box.start(folder, queued(folder), work)
    assert inside.wait(5)
    box.delete(jid)
    assert box.list(("id", "created_at")) == []
    assert wait_for(lambda: jid not in box._live)  # the cancel ends it
    assert not folder.exists() and [p.name for p in (tmp_path / "trash").iterdir()] == [f"conversion-{jid}"]


def test_a_restart_is_busy_while_its_thread_runs_and_allowed_once_it_stopped(box):
    work, inside, release = gated(box)
    folder = box.new_folder()
    jid = box.start(folder, queued(folder), work)
    assert inside.wait(5)
    with pytest.raises(rpc.RpcError) as e:
        box.start(folder, queued(folder), work)
    assert (e.value.code, str(e.value)) == ("busy", "This conversion is still running.")
    assert jid in box._live and box.read(folder)["status"] == "running"  # the running job is untouched
    release.set()
    assert finished(box, jid)["status"] == "done"
    work, inside, release = gated(box)
    release.set()
    assert box.start(folder, dict(queued(folder), take=2), work) == jid
    job = finished(box, jid)
    assert (job["status"], job["take"]) == ("done", 2)


def test_a_restart_of_a_job_deleted_since_is_not_found(box):
    folder = box.new_folder()
    jid = box.start(folder, queued(folder), lambda f, c: None)
    finished(box, jid)
    box.delete(jid)
    with pytest.raises(rpc.RpcError) as e:
        box.start(folder, queued(folder), lambda f, c: None)
    assert e.value.code == "not_found" and not box._live


def test_a_delete_of_a_job_deleted_since_is_not_found(box, tmp_path, monkeypatch):
    folder = box.new_folder()
    box.write(folder, queued(folder))
    found = box.find(folder.name)
    box.delete(folder.name)
    monkeypatch.setattr(box, "find", lambda jid: found)  # a second delete (another window) found it first
    with pytest.raises(rpc.RpcError) as e:
        box.delete(folder.name)
    assert e.value.code == "not_found" and len(list((tmp_path / "trash").iterdir())) == 1


def test_server_start_trashes_old_jobs_and_cut_short_uploads_and_clears_stopped_ones(box, tmp_path):
    old, cut, stopped = box.new_folder(), box.new_folder(), box.new_folder()
    (old / "job.json").write_text("{}")
    os.utime(old, (time.time() - 8 * 86400,) * 2)
    (cut / "upload").write_bytes(b"half a file")  # the engine stopped during the upload: no job.json
    for name in ("job.json", "upload", "input.wav"):
        (stopped / name).write_bytes(b"x")
    box.trash_old()
    assert sorted(p.name for p in (tmp_path / "trash").iterdir()) == sorted(f"conversion-{f.name}" for f in (old, cut))
    assert sorted(p.name for p in stopped.iterdir()) == ["input.wav", "job.json"]


# --- staged, resumable jobs ----------------------------------------------------------------------------------

def stopped():
    return rpc.RpcError("cancelled", "Stopped.")


def stage(name, share, log, run=None):
    """A stage whose result is the file `name`: done once it exists."""
    def make(folder, state, progress, cancelled):
        log.append(name)
        if run:
            run(folder, state, progress, cancelled)
        (folder / name).write_text("x")
    return jobs.Stage(name, share, lambda folder, state: (folder / name).exists(), make)


def staged(box, stages):
    return lambda folder, cancel: box.run_stages(folder, stages, cancel.is_set, stopped)


def test_stages_run_in_order_and_a_finished_stage_is_skipped(box):
    log, folder = [], box.new_folder()
    (folder / "one").write_text("x")
    stages = [stage("one", 0.2, log), stage("two", 0.3, log), stage("three", 0.5, log)]
    job = finished(box, box.start(folder, queued(folder), staged(box, stages)))
    assert log == ["two", "three"]
    assert (job["status"], job["progress"], job["stage"]) == ("done", 1.0, "three")


def test_progress_counts_the_shares_of_earlier_stages(box):
    log, seen, folder = [], [], box.new_folder()

    def run(folder, state, progress, cancelled):
        progress(0.5)
        seen.append(json.loads((folder / "job.json").read_text())["progress"])
    stages = [stage("one", 0.2, log), stage("two", 0.3, log, run), stage("three", 0.5, log)]
    finished(box, box.start(folder, queued(folder), staged(box, stages)))
    assert seen == [0.35]


def test_a_paused_stage_leaves_its_status_and_resume_continues_after_it(box):
    log, folder = [], box.new_folder()

    def review(folder, state, progress, cancelled):
        if not state.get("reviewed"):
            raise jobs.Paused("review")
    stages = [stage("one", 0.5, log), jobs.Stage("review", 0, lambda f, s: s.get("reviewed", False), review),
              stage("two", 0.5, log)]
    jid = box.start(folder, queued(folder), staged(box, stages))
    job = finished(box, jid)
    assert (job["status"], job.get("error"), job["stage"]) == ("review", None, "review")
    assert box.list(("id", "created_at", "status"))[0]["status"] == "review"  # not read as interrupted
    box.update(folder, reviewed=True)
    assert box.resume(folder, staged(box, stages)) == jid
    assert finished(box, jid)["status"] == "done" and log == ["one", "two"]


def test_cancel_inside_a_stage_records_cancelled_and_resume_reruns_only_that_stage(box):
    log, inside, folder = [], threading.Event(), box.new_folder()

    def held(folder, state, progress, cancelled):
        inside.set()
        while len(log) == 2:  # held the first time only
            progress(0.5)
            time.sleep(0.02)
    stages = [stage("one", 0.2, log), stage("two", 0.3, log, held), stage("three", 0.5, log)]
    jid = box.start(folder, queued(folder), staged(box, stages))
    assert inside.wait(5)
    box.cancel(jid)
    job = finished(box, jid)
    assert (job["status"], job["stage"]) == ("cancelled", "two") and not (folder / "two").exists()
    box.resume(folder, staged(box, stages))
    assert finished(box, jid)["status"] == "done" and log == ["one", "two", "two", "three"]


def test_resume_interrupted_restarts_stale_jobs_up_to_the_limit(box):
    seen = {}

    def work(folder, cancel):
        seen[folder.name] = box.read(folder)["restarts"]
        box.update(folder, status="done")
    stale, spent, done, review = (box.new_folder() for _ in range(4))
    for folder, status, restarts in ((stale, "running", 0), (spent, "running", 2), (done, "done", 0),
                                     (review, "review", 0)):
        (folder / "job.json").write_text(json.dumps(dict(queued(folder), status=status, restarts=restarts)))
    before = {f.name: (f / "job.json").read_text() for f in (done, review)}
    assert box.resume_interrupted(work) == [stale.name]
    assert finished(box, stale.name)["status"] == "done" and seen == {stale.name: 1}
    job = box.find(spent.name)[1]
    assert (job["status"], job["error"]["code"], job["restarts"]) == ("error", "interrupted", 2)
    assert {f.name: (f / "job.json").read_text() for f in (done, review)} == before


def test_a_job_the_start_will_resume_reads_as_stored_until_it_is_resumed(box):
    """From the moment the engine listens to its resume pass (~0.1 s), a dub about to go on read as interrupted, and
    a page that asked then stopped following it."""
    going, spent = box.new_folder(), box.new_folder()
    for folder, restarts in ((going, 0), (spent, 2)):
        (folder / "job.json").write_text(json.dumps(dict(queued(folder), status="running", restarts=restarts)))
    box.resuming = True  # set by an engine alone on these folders, before it listens
    assert [box.read(f)["status"] for f in (going, spent)] == ["running", "running"]
    assert box.resume_interrupted(lambda folder, cancel: box.update(folder, status="done")) == [going.name]
    assert not box.resuming and finished(box, going.name)["status"] == "done"
    assert box.read(spent)["error"]["code"] == "interrupted"


def test_only_a_job_running_a_stage_counts_a_restart_and_the_oldest_resumes_first(box):
    """A dub queued behind the one that brought the engine down, one waiting for the model and one stopped by a
    normal quit did not bring it down: their restarts stay, so none is left interrupted for another's crashes."""
    seen = []

    def work(folder, cancel):
        state = box.read(folder)
        seen.append((folder.name, state["restarts"], "quit" in state))
        box.update(folder, status="done")
    ran, waited, behind, quit_, spent = folders = [box.new_folder() for _ in range(5)]
    for i, (folder, status, extra) in enumerate(((ran, "running", {"restarts": 0}),
                                                 (waited, "running", {"restarts": 0, "waiting": "Waiting for Design"}),
                                                 (behind, "queued", {"restarts": 0}),
                                                 (quit_, "running", {"restarts": 1, "quit": True}),
                                                 (spent, "queued", {"restarts": 2}))):
        state = dict(queued(folder), created_at=f"2026-12-24T10:00:0{4 - i}Z", status=status) | extra  # last: oldest
        (folder / "job.json").write_text(json.dumps(state))
    assert box.resume_interrupted(work) == [f.name for f in reversed(folders)]
    assert wait_for(lambda: len(seen) == 5)
    assert sorted(seen) == sorted([(ran.name, 1, False), (waited.name, 0, False), (behind.name, 0, False),
                                   (quit_.name, 1, False), (spent.name, 2, False)])


def test_a_normal_quit_marks_the_jobs_still_running(box):
    work, inside, release = gated(box)
    folder, idle = box.new_folder(), box.new_folder()
    (idle / "job.json").write_text(json.dumps(dict(queued(idle), status="done")))
    jid = box.start(folder, queued(folder), work)
    assert inside.wait(5)
    box.quit()
    assert box._stored(folder)["quit"] is True and "quit" not in box._stored(idle)
    release.set()
    assert finished(box, jid)["status"] == "done"


def test_a_finished_stage_resets_restarts(box):
    log, seen, folder = [], [], box.new_folder()
    (folder / "one").write_text("x")

    def run(folder, state, progress, cancelled):
        seen.append(state["restarts"])
    stages = [stage("one", 0.5, log), stage("two", 0.5, log, run)]
    job = finished(box, box.start(folder, dict(queued(folder), restarts=1), staged(box, stages)))
    assert seen == [1] and job["restarts"] == 0  # a skipped stage is no progress; a finished one is


def test_resume_is_busy_while_the_thread_runs(box):
    work, inside, release = gated(box)
    folder = box.new_folder()
    jid = box.start(folder, queued(folder), work)
    assert inside.wait(5)
    with pytest.raises(rpc.RpcError) as e:
        box.resume(folder, work)
    assert (e.value.code, str(e.value)) == ("busy", "This conversion is still running.")
    release.set()
    assert finished(box, jid)["status"] == "done"


def test_lost_patterns_remove_part_files_only(box):
    box.lost = ("upload", "*.part.*")
    folder = box.new_folder()
    for name in ("vocals.part.wav", "input.wav"):
        (folder / name).write_bytes(b"x")
    finished(box, box.start(folder, queued(folder), lambda f, c: None))
    assert sorted(p.name for p in folder.iterdir()) == ["input.wav", "job.json"]
    (folder / "vocals.part.wav").write_bytes(b"x")
    box.trash_old()
    assert sorted(p.name for p in folder.iterdir()) == ["input.wav", "job.json"]
