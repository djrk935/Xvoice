import json, os, re, shutil, subprocess, threading, types, urllib.parse, uuid, wave
from pathlib import Path
import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from voicestudio_engine import analyze, changer, library, models, rpc, server, stt, tts
from test_analyze import syllables, wait_for
from test_library import fake_voice
from test_narrate import probe
from test_server import BASE, PORT, SAME, web  # noqa: F401 (fixtures)

R44, R24, R16 = 44100, 24000, 16000
CHUNK = changer.CHUNK_S * R16


def take(path, seconds=40.0, value=0.3):
    """Speech to the gate: 2.5 s runs of buzzy syllables, 0.5 s apart (pauses to cut in), at 44.1 kHz."""
    x = np.zeros(int(seconds * R44), np.float32)
    for s in np.arange(0.5, seconds - 2.5, 3.0):
        x[int(s * R44):int(s * R44) + int(2.5 * R44)] = syllables(2.5, 150, R44, value)
    sf.write(str(path), x, R44, subtype="PCM_16")
    return path


def quiet_after_talk(path, word_at=None, word_s=0.4, floor=None):
    """Talk to 9 s, then quiet to 30 s (a pink `floor` dBFS, or digital silence) but for one `word_s` s word at
    `word_at` s: the cut falls in the long pause, so the second chunk holds that word and nothing else said, or nothing
    the gate calls speech (cut at 15 s in digital silence, at about 14 s and 24.7 s over a floor)."""
    x = np.zeros(30 * R44, np.float32)
    for s in (0.5, 3.5, 6.5):
        x[int(s * R44):int(s * R44) + int(2.5 * R44)] = syllables(2.5, 150, R44, 0.3)
    if word_at:
        x[word_at * R44:word_at * R44 + int(word_s * R44)] = syllables(word_s, 150, R44, 0.3)
    if floor:
        x += pink(30, floor)
    sf.write(str(path), x, R44, subtype="PCM_16")
    return path


def pink(seconds, dbfs, rate=R44):
    f = np.fft.rfft(np.random.default_rng(0).standard_normal(int(seconds * rate)))
    x = np.fft.irfft(f / np.sqrt(np.maximum(np.arange(len(f)), 1)), int(seconds * rate))
    return (x / np.sqrt(np.mean(x ** 2)) * 10 ** (dbfs / 20)).astype(np.float32)


class Fakes:
    """The models, faked. Kim = identity, one call per 8 s window. The converter gives a chunk back as long as S3Gen
    does (1.5 samples per input sample, rounded up to a token) at a tenth of its level (converted speech is quiet);
    chunks in `loud` come back as loud noise, chunks in `garbled` as something unlike the voice, and chunks in `diluted`
    unlike it only as a whole (as a lone word in a long quiet chunk is); `gate` holds chunk `hold_at`. The speaker check
    keeps what it judged, by chunk. Perth = identity, with the length of each call kept."""

    def __init__(self):
        self.windows, self.chunks, self.marks, self.references, self.marked = 0, [], 0, [], []
        self.loud, self.garbled, self.gate, self.hold_at, self.inside = set(), set(), None, 1, threading.Event()
        self.diluted, self.voices, self.judged = set(), [], []

    def unlike(self, reference):
        self.voices.append(reference)

        def judge(y):
            k = len(self.chunks) - 1  # the chunk just converted
            whole = all(j != k for j, _ in self.judged)  # a chunk is judged whole first
            self.judged.append((k, y.copy()))
            return k in self.garbled or k in self.diluted and whole
        return judge

    def kim(self):
        def fn(piece):
            self.windows += 1
            return piece
        return fn

    def converter(self, reference):
        self.references.append(reference)

        def convert(x16):
            k = len(self.chunks)
            self.chunks.append(len(x16))
            if self.gate and k == self.hold_at:
                self.inside.set()
                assert self.gate.wait(10)
            n = -(-len(x16) // 640) * 960
            if k in self.loud:
                return (0.5 * np.random.default_rng(k).standard_normal(n)).astype(np.float32)
            return (0.1 * np.interp(np.arange(n) * R16 / R24, np.arange(len(x16)), x16)).astype(np.float32)
        return convert

    def mark(self, y):
        self.marks += 1
        self.marked.append(len(y))
        return y


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    d = types.SimpleNamespace(**{k: tmp_path / k for k in ("renders", "voices", "trash", "models")}, tmp=tmp_path)
    for k in ("renders", "voices", "trash", "models"):
        monkeypatch.setenv(f"VS_{k.upper()}_DIR", str(getattr(d, k)))
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    for m in (tts.MLX, tts.TOKENIZER, analyze.KIM, analyze.CAMPP):
        (d.models / m).mkdir(parents=True)
        (d.models / m / ".complete").touch()
    d.voices.mkdir()
    d.renders.mkdir()
    return d


@pytest.fixture
def fakes(dirs, monkeypatch):
    f = Fakes()
    monkeypatch.setattr(analyze, "_kim", f.kim)
    monkeypatch.setattr(changer, "_converter", f.converter)
    monkeypatch.setattr(changer, "_unlike", f.unlike)
    monkeypatch.setattr(changer, "_mark", f.mark)
    yield f
    if f.gate:
        f.gate.set()
    for cid in list(changer._jobs._live):  # no job outlives its test
        changer._jobs._live[cid].set()
    assert wait_for(lambda: not changer._jobs._live, 10)


def call(method, **params):
    out = []
    rpc.handle({"id": "1", "method": method, "params": params}, send=out.append)
    return out[-1]


def result(method, **params):
    r = call(method, **params)
    assert "result" in r, r
    return r["result"]


def start(dirs, src=None, name="My take.wav", voice_id=None, remove_noise=True):
    folder = changer.new_folder()
    shutil.copy(src or take(dirs.tmp / "src.wav"), folder / "upload")
    return changer.start(folder, name, voice_id, remove_noise)


def finished(cid, seconds=60):
    assert wait_for(lambda: result("changer.get", id=cid)["status"] not in ("queued", "running"), seconds)
    return result("changer.get", id=cid)


def folder_of(dirs, cid):
    return dirs.renders / "conversions" / cid


# --- the cut plan ----------------------------------------------------------------------------------------------

def talk(total, pauses=(), level=-20.0, quiet=-60.0):
    """(speech, level, n) of a take of `total` s talking all through but for `pauses` [(start, end) s]."""
    f = lambda s: int(s * R16) // 512  # noqa: E731
    speech, lv = np.ones(f(total), bool), np.full(f(total), level)
    for s, e in pauses:
        speech[f(s):f(e)], lv[f(s):f(e)] = False, quiet
    return speech, lv, int(total * R16)


def test_a_take_of_one_chunk_or_less_is_not_cut():
    assert changer._plan(*talk(15.0)) == [0, CHUNK]


def test_cuts_go_in_the_latest_pause_past_half_a_chunk_on_the_token_grid():
    cuts = changer._plan(*talk(40.0, [(5.0, 5.4), (10.0, 10.4), (13.0, 13.4), (20.0, 20.4), (27.0, 27.4)]))
    assert len(cuts) == 4 and all(c % 640 == 0 for c in cuts[:-1])
    assert cuts[1] / R16 == pytest.approx(13.2, abs=0.05)  # not 10.2: the latest in (7.5 s, 15 s]
    assert cuts[2] / R16 == pytest.approx(27.2, abs=0.05)
    assert max(np.diff(cuts)) <= CHUNK


def test_a_cut_takes_the_frame_nearest_the_pause_middle_among_those_within_3_db_of_its_quietest():
    speech, level, n = talk(20.0, [(13.0, 13.64)], quiet=-40.0)
    p0 = int(13.0 * R16) // 512
    level[p0 + 3], level[p0 + 14] = -70.0, -68.0  # the middle (frames 9-10) sits at -40 dB
    assert changer._plan(speech, level, n)[1] == round(((p0 + 14) * 512 + 256) / 640) * 640


def test_with_no_pause_the_cut_is_the_quietest_frame_of_the_window():
    speech, level, n = talk(40.0)
    level[int(11.0 * R16) // 512] = -30.0
    assert changer._plan(speech, level, n)[1] / R16 == pytest.approx(11.0, abs=0.05)


def test_the_last_two_chunks_are_balanced():
    cuts = changer._plan(*talk(40.0, [(k + 0.7, k + 1.0) for k in range(39)]))
    chunks = np.diff(cuts) / R16
    assert len(chunks) == 3 and abs(chunks[1] - chunks[2]) < 1.5 and min(chunks) > 10, chunks  # not 15 + 10


@pytest.mark.parametrize("total", [15.01, 29.99, 30.0, 31.0, 45.5, 600.0])
def test_no_chunk_is_over_15_s_nor_under_a_quarter_of_that(total):
    cuts = changer._plan(*talk(total))
    assert cuts[0] == 0 and cuts[-1] == int(total * R16) and all(c % 640 == 0 for c in cuts[:-1])
    assert max(np.diff(cuts)) <= CHUNK and min(np.diff(cuts)) >= CHUNK // 4, np.diff(cuts) / R16


# --- joining, levelling, refusing, guarding ---------------------------------------------------------------------

def chunk_outputs(signal, cuts, pad):
    """What S3Gen gives back for each chunk of a take whose conversion is `signal` (24 kHz)."""
    long = np.concatenate([signal, np.zeros(2000, np.float32)])
    outs = []
    for c0, c1 in zip(cuts, cuts[1:]):
        a, b = max(0, c0 - pad), min(cuts[-1], c1 + pad)
        outs.append(long[a * 3 // 2:a * 3 // 2 + -(-(b - a) // 640) * 960].copy())
    return outs


def test_the_join_is_the_whole_take_at_its_exact_length():
    n = 37 * R16 + 123
    signal = np.sin(2 * np.pi * 220 * np.arange(n * 3 // 2) / R24).astype(np.float32)
    cuts = [0, 14 * R16, 26 * R16 + 640, n]
    y = changer._join(chunk_outputs(signal, cuts, 3200), cuts, 3200, n * 3 // 2)
    assert len(y) == n * 3 // 2 and np.abs(y - signal).max() < 1e-5


def test_the_join_crossfades_20_ms_centred_on_each_cut_never_a_step():
    cuts, pad = [0, 10 * R16, 20 * R16], 3200
    outs = [np.full(-(-(min(20 * R16, c1 + pad) - max(0, c0 - pad)) // 640) * 960, v, np.float32)
            for (c0, c1), v in zip(zip(cuts, cuts[1:]), (0.5, -0.5))]
    y = changer._join(outs, cuts, pad, 20 * R24)
    cut = 10 * R24
    assert np.all(y[:cut - 240] == 0.5) and np.all(y[cut + 240:] == -0.5)
    assert np.abs(np.diff(y)).max() <= 1.0 / 480 + 1e-6  # one step of a 480-sample ramp


def test_levelling_brings_the_take_to_minus_16_lufs_under_minus_1_dbfs():
    y = changer._level(syllables(10, 150, R24, 0.05))
    assert analyze._lufs(y, R24) == pytest.approx(-16, abs=0.1) and np.abs(y).max() <= 10 ** (-1 / 20)


def test_levelling_lowers_the_gain_when_the_peak_would_pass_minus_1_dbfs():
    x = syllables(10, 150, R24, 0.05)
    x[R24] = 0.4  # one click
    y = changer._level(x)
    assert np.abs(y).max() == pytest.approx(10 ** (-1 / 20), rel=1e-4) and analyze._lufs(y, R24) < -16.5


@pytest.mark.parametrize("speech_s, loudness, remove_noise, refused", [
    (2.0, -30, True, False), (2.0, -30, False, False), (0.9, -30, True, True), (0.9, -30, False, True),
    (2.0, -61, True, True), (2.0, -61, False, False), (1.0, -59.9, True, False)])
def test_no_speech_is_under_1_s_of_speech_or_with_removal_a_stem_under_minus_60_lufs(speech_s, loudness,
                                                                                    remove_noise, refused):
    assert changer._refuse(speech_s, loudness, remove_noise) == refused


def at_lufs(x, lufs):
    return (x * 10 ** ((lufs - analyze._lufs(x, R24)) / 20)).astype(np.float32)


def test_the_guard_mutes_a_chunk_louder_than_converted_speech():
    noise = (10 ** (-9 / 20) * np.random.default_rng(0).standard_normal(10 * R24)).astype(np.float32)
    speech = syllables(10, 150, R24)
    assert changer._too_loud(noise) and changer._too_loud(at_lufs(speech, changer.GUARD_LUFS + 1))
    assert not changer._too_loud(at_lufs(speech, -27)) and not changer._too_loud(at_lufs(speech, changer.GUARD_LUFS - 1))


def test_jobs_overlapping_share_one_cache_limit_restored_by_the_last_out():
    import mlx.core as mx
    before = mx.set_cache_limit(123_456_789)
    try:
        a, b = analyze._no_cache(), analyze._no_cache()
        a.__enter__()
        b.__enter__()
        a.__exit__(None, None, None)
        assert mx.set_cache_limit(0) == 0  # b still runs: no cache
        b.__exit__(None, None, None)
        assert mx.set_cache_limit(123_456_789) == 123_456_789
    finally:
        mx.set_cache_limit(before)


# --- the job --------------------------------------------------------------------------------------------------

def test_a_conversion_is_the_take_in_the_voice_at_its_length_levelled_and_marked_chunk_by_chunk(dirs, fakes):
    cid = start(dirs)
    c = finished(cid)
    assert c["status"] == "done", c
    assert {k: c[k] for k in ("stage", "progress", "waiting", "voice_id", "voice_name", "remove_noise", "muted",
                              "warnings", "file_name")} == {
        "stage": "convert", "progress": 1.0, "waiting": None, "voice_id": None, "voice_name": "Studio Default",
        "remove_noise": True, "muted": [], "warnings": [], "file_name": "My take.wav"}
    assert c["duration_s"] == pytest.approx(40, abs=0.01) and c["created_at"].endswith("Z")
    assert sorted(p.name for p in folder_of(dirs, cid).iterdir()) == ["input.wav", "job.json", "out.wav", "stem.wav"]
    with wave.open(str(folder_of(dirs, cid) / "out.wav")) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (R24, 1, 2)
        assert abs(w.getnframes() - 40 * R24) <= 2
    y = sf.read(str(folder_of(dirs, cid) / "out.wav"), dtype="float32")[0]
    assert analyze._lufs(y, R24) == pytest.approx(-16, abs=0.2)
    assert len(fakes.chunks) == 3 and fakes.references == [tts.STUDIO_DEFAULT]
    # each chunk's output marked on its own: Perth over a whole 10-minute take took about 3 GB at the end
    assert fakes.marked == [-(-n // 640) * 960 for n in fakes.chunks]
    assert fakes.voices == fakes.references and [k for k, _ in fakes.judged] == [0, 1, 2]  # once each, whole:
    assert sum(len(y) for _, y in fakes.judged) == 40 * R24  # speech the gate hears in scraps is judged in context
    assert fakes.windows == 9  # Kim: 8 s windows every 4 s over 40 s


def test_without_removal_kim_never_runs(dirs, fakes):
    c = finished(start(dirs, remove_noise=False))
    assert c["status"] == "done" and fakes.windows == 0
    assert not (folder_of(dirs, c["id"]) / "stem.wav").exists()


def test_another_voice_on_the_same_take_reuses_the_stem(dirs, fakes):
    cid = start(dirs)
    assert finished(cid)["status"] == "done"
    vid = fake_voice(dirs.voices, name="Amira")
    assert result("changer.convert", id=cid, voice_id=vid, remove_noise=True) == {}
    c = finished(cid)
    assert (c["status"], c["voice_id"], c["voice_name"], c["file_name"]) == ("done", vid, "Amira", "My take.wav")
    assert fakes.windows == 9 and fakes.references[-1] == fakes.voices[-1] == dirs.voices / vid / "reference.wav"
    assert [a["voice_name"] for a in result("changer.list")] == ["Amira"]


def test_a_running_conversion_is_busy(dirs, fakes):
    fakes.gate = threading.Event()
    cid = start(dirs)
    assert fakes.inside.wait(10)
    assert call("changer.convert", id=cid, voice_id=None, remove_noise=True)["error"]["code"] == "busy"
    fakes.gate.set()
    assert finished(cid)["status"] == "done"


def test_cancel_stops_the_job_within_one_chunk(dirs, fakes):
    fakes.gate = threading.Event()
    cid = start(dirs)
    assert fakes.inside.wait(10)
    result("changer.cancel", id=cid)
    fakes.gate.set()
    c = finished(cid, 5)
    assert c["status"] == "cancelled" and len(fakes.chunks) == 2 and c["progress"] < 1
    assert not (folder_of(dirs, cid) / "out.wav").exists()


def test_delete_of_a_running_conversion_stops_it_then_trashes_it(dirs, fakes):
    fakes.gate = threading.Event()
    cid = start(dirs)
    assert fakes.inside.wait(10)
    result("changer.delete", id=cid)
    assert result("changer.list") == []
    fakes.gate.set()
    assert wait_for(lambda: not changer._jobs._live, 5)
    assert not folder_of(dirs, cid).exists() and [p.name for p in dirs.trash.iterdir()] == [f"conversion-{cid}"]


def test_the_voice_deleted_mid_job_ends_it_not_found(dirs, fakes):
    vid = fake_voice(dirs.voices, name="Gone")
    fakes.gate = threading.Event()
    cid = start(dirs, voice_id=vid)
    assert fakes.inside.wait(10)
    shutil.rmtree(dirs.voices / vid)
    fakes.gate.set()
    c = finished(cid)
    assert (c["status"], c["error"]) == ("error", {"code": "not_found",
                                                   "message": "That voice is no longer in the library."})
    assert len(fakes.chunks) == 2 and not (folder_of(dirs, cid) / "out.wav").exists()


def test_a_job_the_server_stopped_reads_as_interrupted(dirs):
    folder = changer.new_folder()
    (folder / "job.json").write_text(json.dumps({"id": folder.name, "created_at": "2026-12-23T00:00:00Z",
                                                 "file_name": "a.m4a", "voice_name": "V", "status": "running"}))
    c = result("changer.get", id=folder.name)
    assert (c["status"], c["error"]) == ("error", {"code": "interrupted", "message": (
        "Voice Studio was closed while this ran. Convert it again.")})
    assert result("changer.list")[0]["status"] == "error"


def test_server_start_trashes_cut_short_uploads_and_old_jobs_and_clears_what_stopped_jobs_left(dirs):
    cut, stopped = changer.new_folder(), changer.new_folder()
    (cut / "upload").write_bytes(b"half a file")
    (stopped / "job.json").write_text(json.dumps({"id": stopped.name, "status": "running"}))
    for name in ("upload", "input.tmp.wav", "stem.tmp.wav", "input.wav"):
        (stopped / name).write_bytes(b"x")
    changer.trash_old()
    assert [p.name for p in dirs.trash.iterdir()] == [f"conversion-{cut.name}"]
    assert sorted(p.name for p in stopped.iterdir()) == ["input.wav", "job.json"]


@pytest.mark.parametrize("remove_noise", [True, False])
def test_a_silent_take_is_refused_as_no_speech(dirs, fakes, remove_noise):
    sf.write(str(dirs.tmp / "silence.wav"), np.zeros(20 * R44, np.float32), R44, subtype="PCM_16")
    c = finished(start(dirs, dirs.tmp / "silence.wav", remove_noise=remove_noise))
    assert c["error"]["code"] == "no_speech" and fakes.chunks == []
    assert ("Try turning on Remove background noise." in c["error"]["message"]) is not remove_noise


def test_pink_noise_is_refused_as_no_speech(dirs, fakes):
    sf.write(str(dirs.tmp / "pink.wav"), pink(20, -40), R44, subtype="FLOAT")
    assert finished(start(dirs, dirs.tmp / "pink.wav", remove_noise=False))["error"]["code"] == "no_speech"


@pytest.mark.parametrize("noise", ["loud", "garbled"])
def test_a_chunk_of_noise_is_muted_and_listed(dirs, fakes, noise):
    getattr(fakes, noise).add(1)
    cid = start(dirs)
    c = finished(cid)
    assert c["status"] == "done" and len(c["muted"]) == 1 and c["warnings"]
    start_s, end_s = c["muted"][0]
    assert 10 < start_s < end_s < 32
    y = sf.read(str(folder_of(dirs, cid) / "out.wav"), dtype="float32")[0]
    assert np.abs(y[int((start_s + 0.02) * R24):int((end_s - 0.02) * R24)]).max() == 0
    assert np.abs(y[:int((start_s - 0.02) * R24)]).max() > 0.1


@pytest.mark.parametrize("noise", ["loud", "garbled"])
def test_every_chunk_of_noise_is_no_speech(dirs, fakes, noise):
    getattr(fakes, noise).update({0, 1, 2})
    c = finished(start(dirs))
    assert c["error"]["code"] == "no_speech" and fakes.marks == 0


def test_the_gates_frames_map_onto_24_khz_samples_768_a_frame():
    on = lambda mask, n, start: np.flatnonzero(changer._frames(n, np.array(mask, bool), start))  # noqa: E731
    assert np.array_equal(on([0, 0, 1, 1, 0, 0], 6 * 768, 0), np.arange(2 * 768, 4 * 768))
    # two frames in, and past the gate's last frame (a take's last part-frame has none): that last frame's verdict
    assert np.array_equal(on([1, 1, 0, 1], 3 * 768, 2 * 512), np.arange(768, 3 * 768))
    assert on([0] * 6, 6 * 768, 0).size == 0


def test_a_lone_word_unlike_the_voice_only_with_the_quiet_around_it_keeps_just_the_word(dirs, fakes):
    fakes.diluted.add(1)  # as CAM++ hears a 0.4 s word in a long quiet chunk
    cid = start(dirs, quiet_after_talk(dirs.tmp / "word.wav", word_at=19, floor=-60))
    c = finished(cid)
    assert (c["status"], c["muted"], c["warnings"]) == ("done", [], [])
    whole, said = [y for k, y in fakes.judged if k == 1]
    assert 0.3 * R24 < len(said) < 0.7 * R24 < len(whole)  # judged again, on the word alone
    assert all(np.sqrt(np.mean(part ** 2)) > 0.003 for part in np.array_split(said, 3))  # the word, not the floor
    y = sf.read(str(folder_of(dirs, cid) / "out.wav"), dtype="float32")[0]
    peak = lambda a, b: np.abs(y[int(a * R24):int(b * R24)]).max()  # noqa: E731
    assert peak(10, 13) > 0 and peak(19, 19.3) > 0.01  # the talk's chunk whole, floor and all; the word
    assert peak(17, 18.6) == peak(19.8, 21) == 0 < peak(19.45, 19.58)  # the rest of the chunk, but a PAD_S margin


def test_a_stretch_with_nothing_said_is_judged_whole_and_muted_without_a_warning(dirs, fakes):
    fakes.garbled.add(1)
    c = finished(start(dirs, quiet_after_talk(dirs.tmp / "quiet.wav")))
    assert (c["status"], c["muted"], c["warnings"]) == ("done", [], [])
    assert [len(y) for k, y in fakes.judged if k == 1] == [15 * R24]  # once, all of it: the gate heard no speech


def test_a_take_whose_every_chunk_is_muted_is_no_speech_even_where_nothing_was_said(dirs, fakes):
    fakes.garbled.update({0, 1})
    assert finished(start(dirs, quiet_after_talk(dirs.tmp / "quiet.wav")))["error"]["code"] == "no_speech"


@pytest.mark.parametrize("word_s, diluted, outcome", [(1.1, False, "no_speech"), (1.6, False, "done"),
                                                      (1.6, True, "done")])  # the gate hears 0.90 s, 1.25 s
def test_a_take_needs_a_second_of_speech_left_in_the_voice(dirs, fakes, word_s, diluted, outcome):
    fakes.garbled.add(0)  # the talk came out as noise: only the word is left in the voice, whole or on its own
    fakes.diluted.update({1} if diluted else set())
    c = finished(start(dirs, quiet_after_talk(dirs.tmp / "word.wav", word_at=19, word_s=word_s)))
    assert (c["error"]["code"] if c["status"] == "error" else c["status"]) == outcome


def test_a_voice_deleted_while_it_loads_is_not_found(dirs):
    with pytest.raises(rpc.RpcError) as e:
        changer._voice(dirs.tmp / "gone.wav", R16)
    assert e.value.code == "not_found"


def test_a_chunk_unlike_the_voice_is_noise_and_one_too_short_to_embed_is_left_alone(dirs, monkeypatch):
    sf.write(str(dirs.tmp / "ref.wav"), syllables(14, 150, R24), R24, subtype="PCM_16")
    near = lambda cos: [cos, (1 - cos ** 2) ** 0.5]  # noqa: E731 (a unit vector at that cosine to [1, 0])
    prints, heard = iter([[1, 0], near(changer.SIM_FLOOR + 0.01), near(changer.SIM_FLOOR - 0.01), [0, 0]]), []

    def embedder():
        def embed(x):
            heard.append(len(x))
            return np.array(next(prints), np.float32)
        return embed
    monkeypatch.setattr(analyze, "_embedder", embedder)
    unlike = changer._unlike(dirs.tmp / "ref.wav")
    assert [unlike(np.zeros(3 * R24, np.float32)) for _ in range(3)] == [False, True, False]
    assert heard == [changer.REF_S * R16] + [3 * R16] * 3  # the voice as S3Gen hears it: its first REF_S seconds


def test_the_speaker_check_is_needed_with_noise_removal_on_or_off(dirs):
    (dirs.models / analyze.CAMPP / ".complete").unlink()
    assert changer.missing(False) == changer.missing(True) == [models.MANIFEST[analyze.CAMPP].name]


def test_too_long_and_unreadable_files_end_the_job_with_an_error(dirs, fakes, monkeypatch):
    monkeypatch.setattr(changer, "MAX_S", 30)
    assert finished(start(dirs))["error"] == {"code": "too_long", "message": "That file is longer than 0 minutes."}
    (dirs.tmp / "junk.wav").write_bytes(b"not audio at all")
    cid = start(dirs, dirs.tmp / "junk.wav")
    assert finished(cid)["error"]["code"] == "unreadable_audio"
    assert sorted(p.name for p in folder_of(dirs, cid).iterdir()) == ["job.json"]
    r = call("changer.convert", id=cid, voice_id=None, remove_noise=False)
    assert r["error"]["code"] == "not_found"


def test_the_cache_limit_is_restored_after_a_failed_job(dirs, fakes):
    import mlx.core as mx
    before = mx.set_cache_limit(987_654_321)
    try:
        fakes.loud = {0, 1, 2}
        assert finished(start(dirs))["status"] == "error"
        assert mx.set_cache_limit(987_654_321) == 987_654_321
    finally:
        mx.set_cache_limit(before)


@pytest.mark.parametrize("params, code", [({"remove_noise": "yes"}, "bad_params"), ({"remove_noise": 1}, "bad_params"),
                                          ({"voice_id": str(uuid.uuid4())}, "not_found"),
                                          ({"voice_id": "../x"}, "not_found")])
def test_convert_checks_its_params(dirs, fakes, params, code):
    cid = start(dirs)
    assert finished(cid)["status"] == "done"
    assert call("changer.convert", **({"id": cid, "voice_id": None, "remove_noise": True} | params))["error"][
        "code"] == code


def test_convert_needs_kim_only_to_remove_the_background_of_a_take_without_a_stem(dirs, fakes):
    cid = start(dirs, remove_noise=False)
    assert finished(cid)["status"] == "done"
    (dirs.models / analyze.KIM / ".complete").unlink()
    r = call("changer.convert", id=cid, voice_id=None, remove_noise=True)
    assert r["error"]["code"] == "model_missing" and models.MANIFEST[analyze.KIM].name in r["error"]["message"]
    assert result("changer.convert", id=cid, voice_id=None, remove_noise=False) == {}
    assert finished(cid)["status"] == "done"


@pytest.mark.parametrize("bad", ["../x", "nope", str(uuid.uuid4()), str(uuid.uuid4()).upper(), None, 3])
def test_unknown_or_malformed_ids_are_not_found(dirs, bad):
    for method in ("changer.get", "changer.cancel", "changer.delete", "changer.convert"):
        assert call(method, id=bad)["error"]["code"] == "not_found"


def test_the_rpc_methods_are_registered():
    assert {"changer.get", "changer.convert", "changer.cancel", "changer.delete", "changer.list"} <= set(rpc.HANDLERS)


# --- waiting for the model, and what keeps working -------------------------------------------------------------

def test_a_conversion_waits_for_narrate_says_so_and_can_be_cancelled(dirs, fakes, monkeypatch):
    tts._holder[0] = "narration"  # as the holder of tts._lock names itself
    assert tts._lock.acquire(timeout=5)
    try:
        cid = start(dirs)
        assert wait_for(lambda: result("changer.get", id=cid)["waiting"] == "Waiting for Narrate to finish", 10)
        result("changer.cancel", id=cid)
        c = finished(cid, 5)
        assert (c["status"], c["waiting"], fakes.windows) == ("cancelled", None, 0)
    finally:
        tts._lock.release()


def test_a_conversion_waits_for_an_analysis_stage_and_for_another_conversion(dirs, fakes, monkeypatch):
    monkeypatch.setattr(analyze, "_free_whisper", lambda: None)
    inside, leave = threading.Event(), threading.Event()

    def stage():
        with analyze._alone(lambda: False, lambda m: None):
            inside.set()
            leave.wait(10)
    t = threading.Thread(target=stage)
    t.start()
    assert inside.wait(5)
    fakes.gate = threading.Event()
    first = start(dirs)
    assert wait_for(lambda: result("changer.get", id=first)["waiting"] == "Waiting for Analyze & Clone to finish", 10)
    leave.set()
    t.join(5)
    assert fakes.inside.wait(10)
    second = start(dirs)
    assert wait_for(lambda: result("changer.get", id=second)["waiting"] == "Waiting for another conversion to finish",
                    10)
    fakes.gate.set()
    assert finished(first)["status"] == finished(second)["status"] == "done"


def test_a_conversion_waiting_on_a_dub_synthesis_says_dub(dirs, fakes, monkeypatch):
    inside, leave = threading.Event(), threading.Event()

    class Held:  # a loaded TTS model whose take lasts until released
        kind = "mlx"

        def generate(self, text, language, reference, exaggeration):
            inside.set()
            leave.wait(10)
            return np.zeros(240, np.float32)
    monkeypatch.setattr(tts, "_backend", lambda kind: Held())
    t = threading.Thread(target=lambda: tts.synthesize("Hola.", "es", None, me="dub"))
    t.start()
    assert inside.wait(5) and tts._holder[0] == "dub"
    cid = start(dirs)
    assert wait_for(lambda: result("changer.get", id=cid)["waiting"] == "Waiting for Dub to finish", 10)
    leave.set()
    t.join(5)
    assert finished(cid)["status"] == "done"


def test_while_a_conversion_runs_narrate_and_analysis_stages_wait_saying_so_and_dictation_works(dirs, fakes):
    fakes.gate = threading.Event()
    cid = start(dirs)
    assert fakes.inside.wait(10)
    assert not models.analyzing.locked() and not stt.busy()  # Dictate and Transcribe are not held up
    said, stop, codes = [], threading.Event(), []

    def run(fn):
        def target():
            try:
                fn()
            except rpc.RpcError as e:
                codes.append(e.code)
        t = threading.Thread(target=target)
        t.start()
        return t

    def stage():
        with analyze._alone(stop.is_set, said.append):
            pass
    waiters = [run(lambda: tts.synthesize("Hello.", "en", None, cancelled=stop.is_set, waiting=said.append)),
               run(stage)]
    assert wait_for(lambda: said.count("Waiting for the Voice Changer to finish") == 2, 5), said
    stop.set()
    for t in waiters:
        t.join(5)
    assert codes == ["cancelled", "cancelled"]
    fakes.gate.set()
    assert finished(cid)["status"] == "done"


# --- the HTTP routes ---------------------------------------------------------------------------------------------

@pytest.fixture
def client(web, dirs):
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        yield c


def post(client, path, name="My take.wav", **fields):
    with open(path, "rb") as f:
        return client.post("/api/changer", headers=SAME, files={"file": (name, f, "audio/wav")}, data=fields)


def conversions(dirs):
    d = dirs.renders / "conversions"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def test_upload_starts_a_job_into_the_chosen_voice(client, dirs, fakes):
    vid = fake_voice(dirs.voices, name="Amira")
    r = post(client, take(dirs.tmp / "src.wav"), "Interview.mp4", voice_id=vid, remove_noise="0")
    assert r.status_code == 201
    c = finished(r.json()["id"])
    assert (c["status"], c["file_name"], c["voice_name"], c["remove_noise"]) == ("done", "Interview.mp4", "Amira", False)


def test_upload_defaults_to_studio_default_with_removal_on(client, dirs, fakes):
    r = post(client, take(dirs.tmp / "src.wav"))
    c = finished(r.json()["id"])
    assert (c["voice_id"], c["voice_name"], c["remove_noise"]) == (None, "Studio Default", True)


def test_upload_is_refused_with_409_before_it_is_read_when_chatterbox_is_missing(client, dirs, fakes):
    (dirs.models / tts.MLX / ".complete").unlink()
    r = post(client, take(dirs.tmp / "src.wav"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "model_missing"
    assert models.MANIFEST[tts.MLX].name in r.json()["error"]["message"] and conversions(dirs) == []


def test_upload_needs_kim_only_with_removal_on(client, dirs, fakes):
    (dirs.models / analyze.KIM / ".complete").unlink()
    r = post(client, take(dirs.tmp / "src.wav"), remove_noise="1")
    assert r.status_code == 409 and models.MANIFEST[analyze.KIM].name in r.json()["error"]["message"]
    assert conversions(dirs) == []
    assert post(client, dirs.tmp / "src.wav", remove_noise="0").status_code == 201


@pytest.mark.parametrize("fields, status, code", [({"voice_id": str(uuid.uuid4())}, 404, "not_found"),
                                                  ({"voice_id": "../x"}, 404, "not_found"),
                                                  ({"remove_noise": "yes"}, 400, "bad_params")])
def test_upload_with_an_unknown_voice_or_bad_field_leaves_nothing(client, dirs, fakes, fields, status, code):
    r = post(client, take(dirs.tmp / "src.wav"), **fields)
    assert r.status_code == status and r.json()["error"]["code"] == code and conversions(dirs) == []


def test_upload_needs_our_origin_and_a_file(client, dirs, fakes):
    with open(take(dirs.tmp / "src.wav"), "rb") as f:
        assert client.post("/api/changer", files={"file": ("a.wav", f)}).status_code == 403
    assert client.post("/api/changer", headers=SAME, data={"voice_id": ""}).status_code == 400
    assert conversions(dirs) == []


def test_upload_over_the_limit_is_413_and_leaves_nothing(client, dirs, fakes, monkeypatch):
    monkeypatch.setattr(server, "MAX_UPLOAD", 1000)
    r = post(client, take(dirs.tmp / "src.wav"))
    assert r.status_code == 413 and conversions(dirs) == []


def test_the_take_and_the_result_are_served_once_ready(client, dirs, fakes):
    fakes.gate = threading.Event()
    cid = post(client, take(dirs.tmp / "src.wav")).json()["id"]
    assert fakes.inside.wait(10)
    r = client.get(f"/api/changer/{cid}/input.wav")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    assert client.get(f"/api/changer/{cid}/out.wav").status_code == 404
    assert client.get(f"/api/changer/{cid}/export", params={"format": "wav"}).status_code == 409
    fakes.gate.set()
    assert finished(cid)["status"] == "done"
    r = client.get(f"/api/changer/{cid}/out.wav")
    assert r.status_code == 200 and r.content == (folder_of(dirs, cid) / "out.wav").read_bytes()


@pytest.mark.parametrize("path", ["/api/changer/{ID}/out.wav", "/api/changer/{ID}/input.wav",
                                  "/api/changer/not-a-uuid/out.wav", "/api/changer/..%2F..%2Fetc/input.wav",
                                  f"/api/changer/{uuid.uuid4()}/out.wav",
                                  f"/api/changer/{uuid.uuid4()}/export?format=wav",
                                  "/api/changer/..%2Fx/export?format=wav"])
def test_routes_404_for_bad_ids(client, dirs, fakes, path):
    cid = start(dirs)
    assert finished(cid)["status"] == "done"
    assert client.get(path.replace("{ID}", cid.upper())).status_code == 404


@pytest.mark.parametrize("fmt, media_type", [("wav", "audio/wav"), ("mp3", "audio/mpeg"), ("m4a", "audio/mp4")])
def test_export_is_the_result_labelled_ai_generated(client, dirs, fakes, fmt, media_type):
    cid = start(dirs)
    assert finished(cid)["status"] == "done"
    r = client.get(f"/api/changer/{cid}/export", params={"format": fmt})
    assert r.status_code == 200 and r.headers["content-type"] == media_type
    (dirs.tmp / f"out.{fmt}").write_bytes(r.content)
    duration, comment = probe(dirs.tmp / f"out.{fmt}")
    assert comment == "AI-generated by Voice Studio" and duration == pytest.approx(40, abs=0.1)


@pytest.mark.parametrize("fmt", ["", "ogg", "WAV"])
def test_export_format_must_be_wav_mp3_or_m4a(client, dirs, fakes, fmt):
    cid = start(dirs)
    assert finished(cid)["status"] == "done"
    r = client.get(f"/api/changer/{cid}/export", params={"format": fmt})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_params"


def disposition(r):
    m = re.fullmatch(r"""attachment; filename="([^"]*)"; filename\*=UTF-8''([A-Za-z0-9%._~-]*)""",
                     r.headers["content-disposition"])
    assert m, r.headers["content-disposition"]
    return m[1], urllib.parse.unquote(m[2])


@pytest.mark.parametrize("file_name, voice, plain, name", [
    ("My take.wav", None, "My take - Studio Default.wav", "My take – Studio Default.wav"),
    ("", None, "Recording - Studio Default.wav", "Recording – Studio Default.wav"),
    ("Été.m4a", "Zoë", "Ete - Zoe.wav", "Été – Zoë.wav"),
    ('a"/b\\:c\r\n.mp4', "李", "bc - voice.wav", "bc – 李.wav")])
def test_export_is_named_after_the_take_and_the_voice(client, dirs, fakes, file_name, voice, plain, name):
    vid = fake_voice(dirs.voices, name=voice) if voice else None
    cid = start(dirs, name=file_name, voice_id=vid)
    assert finished(cid)["status"] == "done"
    assert disposition(client.get(f"/api/changer/{cid}/export", params={"format": "wav"})) == (plain, name)


def test_main_trashes_old_conversions(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(changer, "trash_old", lambda: called.append(1))
    monkeypatch.setattr(server.uvicorn, "Server", lambda config: types.SimpleNamespace(run=lambda: None,
                                                                                         started=True))
    for k, v in (("VS_MODELS_DIR", "m"), ("VS_VOICES_DIR", "v"), ("VS_RENDERS_DIR", "r"), ("VS_TRASH_DIR", "trash")):
        monkeypatch.setenv(k, str(tmp_path / v))
    monkeypatch.setenv("VS_NO_BROWSER", "1")
    monkeypatch.setenv("HF_HUB_OFFLINE", os.environ.get("HF_HUB_OFFLINE", "0"))
    server.main()
    assert called == [1]


def test_the_watermark_cannot_take_the_peak_over_the_ceiling(dirs, fakes, monkeypatch):
    def mark(y):  # a mark that moves one sample up to full scale
        y = y.copy()
        y[len(y) // 2] = 1.0
        return y
    monkeypatch.setattr(changer, "_mark", mark)
    cid = start(dirs)
    assert finished(cid)["status"] == "done"
    y = sf.read(str(folder_of(dirs, cid) / "out.wav"), dtype="float32")[0]
    assert np.abs(y).max() <= 10 ** (changer.PEAK_DBFS / 20) + 1 / 32768


# --- the real models (opt-in: VS_TEST_MODELS_DIR) ----------------------------------------------------------------

TAKE = ("Good morning, and thank you for coming in so early today. I want to walk you through the plan for the new "
        "garden behind the library. We start in the spring, as soon as the ground is soft enough to dig. The first "
        "beds go along the south wall, where the sun stays longest in the afternoon. After that we lay a gravel path "
        "between them, wide enough for a wheelbarrow and for two people walking side by side. In the summer the "
        "children from the school next door will help us plant tomatoes, beans and sunflowers. By the autumn, if "
        "the weather is kind to us, there should be enough for everyone to take something home.")
TARGET = ("This is the voice the take will come back in. I read a few calm sentences so there is enough of it to "
          "hear: the weather was mild, the train was on time, and the coffee was still warm when I arrived.")


def real_models_dir():
    d = os.environ.get("VS_TEST_MODELS_DIR")
    need = (tts.MLX, tts.TOKENIZER, analyze.KIM, analyze.CAMPP)
    return Path(d) if d and all((Path(d) / m / ".complete").exists() for m in need) else None


@pytest.fixture
def real(tmp_path, monkeypatch):
    d = real_models_dir()
    if d is None or not shutil.which("say"):
        pytest.skip("set VS_TEST_MODELS_DIR to a models dir with Chatterbox (MLX), its tokenizer, Kim and CAM++, "
                    "on macOS")
    monkeypatch.setenv("VS_MODELS_DIR", str(d))  # read only
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    for k in ("renders", "voices", "trash"):
        (tmp_path / k).mkdir()
        monkeypatch.setenv(f"VS_{k.upper()}_DIR", str(tmp_path / k))
    yield types.SimpleNamespace(voices=tmp_path / "voices", renders=tmp_path / "renders")
    tts._unload()


@pytest.fixture(scope="module")
def said(tmp_path_factory):
    """At 44.1 kHz: a ~40 s take said by `say` (3 chunks), the same at -50 dBFS, a voice to clone (another `say`
    voice), and two beds with no speech in them: pink noise at -40 dBFS and a synthetic street at -25 dBFS."""
    if real_models_dir() is None or not shutil.which("say"):
        pytest.skip("real-model fixtures need VS_TEST_MODELS_DIR and macOS `say`")
    d = tmp_path_factory.mktemp("said")

    def say(voice, text, name):
        subprocess.run(["say", "-v", voice, "-o", str(d / f"{name}.aiff"), text], check=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(d / f"{name}.aiff"), "-ac", "1", "-ar",
                        str(R44), str(d / f"{name}.wav")], check=True)
        return d / f"{name}.wav"

    def write(name, x):
        sf.write(str(d / f"{name}.wav"), x.astype(np.float32), R44, subtype="FLOAT")
        return d / f"{name}.wav"

    spoken = say("Daniel", TAKE, "take")
    x = sf.read(str(spoken), dtype="float32")[0]
    assert 31 <= len(x) / R44 <= 45, len(x) / R44
    rng, t = np.random.default_rng(1), np.arange(20 * R44) / R44
    rumble = np.cumsum(rng.standard_normal(len(t)))
    rumble -= np.convolve(rumble, np.ones(4410) / 4410, "same")  # brown noise without its drift
    cars = sum(np.exp(-((t - c) / 1.5) ** 2) for c in (3, 9, 15)) * rng.standard_normal(len(t))
    horn = ((t % 7 > 5) & (t % 7 < 5.4)) * (np.sin(2 * np.pi * 420 * t) + np.sin(2 * np.pi * 520 * t))
    street = rumble / rumble.std() + 0.8 * cars + 0.3 * horn
    return types.SimpleNamespace(take=spoken, target=say("Samantha", TARGET, "target"),
                                 quiet=write("quiet", x * 10 ** (-50 / 20) / np.sqrt(np.mean(x ** 2))),
                                 pink=write("pink", pink(20, -40)),
                                 street=write("street", street * 10 ** (-25 / 20) / np.sqrt(np.mean(street ** 2))))


def start_file(src, voice_id=None, remove_noise=True):
    folder = changer.new_folder()
    shutil.copy(src, folder / "upload")
    return changer.start(folder, Path(src).name, voice_id, remove_noise)


@pytest.mark.model
@pytest.mark.parametrize("cloned", [False, True], ids=["studio-default", "cloned-voice"])
def test_real_a_take_comes_back_in_the_voice_as_long_marked_and_off_the_clamp(real, said, monkeypatch, cloned):
    import perth
    from mlx_audio.utils import resample_audio
    voice = library.import_voice(said.target, "Samantha", ["en"], True)["id"] if cloned else None
    peaks, converter = [], changer._converter

    def watched(reference):
        convert = converter(reference)

        def run(x16):
            y = convert(x16)
            peaks.append(float(np.abs(y).max()))
            return y
        return run
    monkeypatch.setattr(changer, "_converter", watched)
    c = finished(start_file(said.take, voice, remove_noise=False), 600)
    assert c["status"] == "done" and c["muted"] == [], c
    assert len(peaks) == 3 and max(peaks) < 0.99, peaks  # HiFT clamps at 0.99
    y = sf.read(str(real.renders / "conversions" / c["id"] / "out.wav"), dtype="float32")[0]
    assert abs(len(y) / R24 - c["duration_s"]) <= 0.04  # one token
    assert np.mean(perth.PerthImplicitWatermarker().get_watermark(y, sample_rate=R24)) > 0.9
    tts._unload()
    embed = analyze._embedder()
    target = sf.read(str(real.voices / voice / "reference.wav" if cloned else tts.STUDIO_DEFAULT), dtype="float32")[0]
    t = embed(resample_audio(target, R24, R16))
    source = embed(changer._to16(sf.read(str(said.take), dtype="float32")[0]))
    assert embed(resample_audio(y, R24, R16)) @ t > source @ t + 0.1


@pytest.mark.model
@pytest.mark.parametrize("remove_noise", [False, True], ids=["removal-off", "removal-on"])
@pytest.mark.parametrize("bed", ["pink", "street"])
def test_real_a_take_with_no_speech_is_refused_or_muted_whole(real, said, bed, remove_noise):
    c = finished(start_file(getattr(said, bed), remove_noise=remove_noise), 600)
    assert (c["status"], c.get("error", {}).get("code")) == ("error", "no_speech"), c


@pytest.mark.model
@pytest.mark.parametrize("remove_noise", [False, True], ids=["removal-off", "removal-on"])
def test_real_a_take_at_minus_50_dbfs_converts(real, said, remove_noise):
    c = finished(start_file(said.quiet, remove_noise=remove_noise), 600)
    assert c["status"] == "done" and c["muted"] == [], c


@pytest.mark.model
def test_real_narration_in_another_thread_runs_on_the_model_a_conversion_loaded(real, said):
    c = finished(start_file(said.target, remove_noise=False), 600)  # loads Chatterbox in the job's thread
    assert c["status"] == "done", c
    out = {}

    def narrate():  # as a request does, in a thread of its own
        try:
            out["audio"] = tts.synthesize("The garden opens in the spring.", "en", None)
        except Exception as e:
            out["error"] = e
    t = threading.Thread(target=narrate)
    t.start()
    t.join(600)
    assert "error" not in out, out.get("error")
    assert len(out["audio"]) > R24 // 2
