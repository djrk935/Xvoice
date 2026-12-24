import gc, io, json, os, shutil, subprocess, sys, threading, time, types, uuid, wave, weakref
from pathlib import Path
import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from voicestudio_engine import analyze, models, rpc, server, stt, tts
from test_server import BASE, PORT, SAME, web  # noqa: F401 (fixtures)

R44 = 44100
# The synthetic conversation: A (150 Hz buzz) talks 24.5 s, B (300 Hz buzz) 9 s, 0.6 s between turns
CONVERSATION = [("A", 0.5, 7.0), ("B", 7.6, 11.1), ("A", 11.7, 18.7), ("B", 19.3, 22.3), ("A", 22.9, 28.9),
                ("B", 29.5, 32.0), ("A", 32.6, 37.6)]
LENGTH = 38.2
RAW = {"A": 3, "B": 0}  # the diarizer's own labels: the engine renumbers speakers by talk time


def syllables(seconds, pitch, rate=R44, value=0.3):
    """Buzzy syllables (a square wave, 0.2 s on, 0.1 s off), each fading out as a voice does: speech to stt's
    detector, and not clipped (a flat-topped square wave is, to the clipping check)."""
    t = np.arange(int(rate * seconds)) / rate
    return (value * np.sign(np.sin(2 * np.pi * pitch * t)) * np.exp(-(t % 0.3) / 0.08) * (t % 0.3 < 0.2)
            ).astype(np.float32)


def conversation(path, length=LENGTH, turns=CONVERSATION):
    x = np.zeros(int(length * R44), np.float32)
    for who, s, e in turns:
        x[int(s * R44):int(s * R44) + int((e - s) * R44)] = syllables(e - s, 150 if who == "A" else 300)
    sf.write(str(path), x, R44, subtype="PCM_16")
    return path


def pitch_embed(x):
    """Stands in for CAM++: [energy near 150 Hz, energy near 300 Hz], normalised; zeros for silence."""
    p = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1 / 16000)
    e = np.array([p[(f > 140) & (f < 160)].sum(), p[(f > 290) & (f < 310)].sum()])
    return e / np.linalg.norm(e) if e.sum() > 1e-6 else np.zeros(2)


class Fakes:
    """The models, faked: Kim = identity (one call per window; `gate` holds window `hold_at`), Nemotron = the
    conversation's turns (plus a 0.4 s ghost speaker), CAM++ = pitch_embed, Whisper = `heard` (a function of the
    unit's audio)."""

    def __init__(self):
        self.windows, self.gate, self.hold_at, self.inside = 0, None, 1, threading.Event()
        self.turns = [(s, e, RAW[w]) for w, s, e in CONVERSATION] + [(37.7, 38.1, 5)]
        self.unit_calls = []
        self.heard = lambda x: {"language": "en", "text": "Hello there.", "avg_logprob": -0.3, "compression": 1.2}

    def kim(self):
        def fn(piece):
            self.windows += 1
            if self.gate and self.windows == self.hold_at:
                self.inside.set()
                assert self.gate.wait(10)
            return piece
        return fn

    def transcribe(self, audio, language="auto", progress=None, cancelled=None):
        progress(1.0, "Transcribing")
        segs = [{"start": s, "end": e, "text": f" {w} says turn {i}."} for i, (w, s, e) in enumerate(CONVERSATION)]
        return {"language": "en", "duration_s": len(audio) / 16000, "segments": segs, "text": ""}

    def whisper_unit(self, x16):
        self.unit_calls.append(len(x16) / 16000)
        return self.heard(x16)


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    d = types.SimpleNamespace(renders=tmp_path / "renders", voices=tmp_path / "voices", trash=tmp_path / "trash",
                              models=tmp_path / "models")
    for k in ("renders", "voices", "trash"):
        monkeypatch.setenv(f"VS_{k.upper()}_DIR", str(getattr(d, k)))
    monkeypatch.setenv("VS_MODELS_DIR", str(d.models))
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    for m in analyze.MODELS:
        (d.models / m).mkdir(parents=True)
        (d.models / m / ".complete").touch()
    d.voices.mkdir()
    d.renders.mkdir()
    return d


@pytest.fixture
def fakes(dirs, monkeypatch):
    f = Fakes()
    monkeypatch.setattr(analyze, "_kim", f.kim)
    monkeypatch.setattr(analyze, "_diarize", lambda x16: list(f.turns))
    monkeypatch.setattr(analyze, "_embedder", lambda: pitch_embed)
    monkeypatch.setattr(analyze, "_whisper_unit", f.whisper_unit)
    monkeypatch.setattr(analyze, "_language", lambda x16: "en", raising=False)
    monkeypatch.setattr(analyze, "_free_whisper", lambda: None)
    monkeypatch.setattr(stt, "transcribe", f.transcribe)
    yield f
    if f.gate:
        f.gate.set()
    for aid in list(analyze._jobs._live):  # no job outlives its test
        analyze._jobs._live[aid].set()
    assert wait_for(lambda: not analyze._jobs._live, 10)


def wait_for(cond, seconds=30):
    deadline = time.time() + seconds
    while not cond() and time.time() < deadline:
        time.sleep(0.02)
    return cond()


def call(method, **params):
    out = []
    rpc.handle({"id": "1", "method": method, "params": params}, send=out.append)
    return out[-1]


def result(method, **params):
    r = call(method, **params)
    assert "result" in r, r
    return r["result"]


def start(dirs, src=None, name="conversation.wav"):
    folder = analyze.new_folder()
    shutil.copy(src or conversation(dirs.renders / "src.wav"), folder / "upload")
    return analyze.start(folder, name)


def finished(aid, seconds=60):
    assert wait_for(lambda: result("analyze.get", id=aid)["status"] not in ("queued", "running"), seconds)
    return result("analyze.get", id=aid)


@pytest.fixture
def done(dirs, fakes):
    a = finished(start(dirs))
    assert a["status"] == "done", a
    return a


def spans(who):
    return [(s, e) for w, s, e in CONVERSATION if w == who]


def inside(span, turns, slack=0.2):
    return any(s - slack <= span[0] and span[1] <= e + slack for s, e in turns)


# --- streamed overlap-add ------------------------------------------------------------------------------------

def ola_in_memory(fn, x, chunk, hop):
    """The spike's in-memory overlap-add (8 s / 50% Hann, file ends not faded) that the stream must equal."""
    n = len(x)
    starts = list(range(0, max(1, n - chunk + hop), hop))
    out, wsum = np.zeros(n), np.zeros(n)
    base = np.hanning(chunk + 2)[1:-1]
    for s in starts:
        piece = x[s:s + chunk]
        valid = len(piece)
        y = fn(np.pad(piece, (0, chunk - valid)))[:valid]
        w = base[:valid].copy()
        if s == 0:
            w[:chunk // 2] = 1.0
        if s == starts[-1]:
            w[min(valid, chunk // 2):] = 1.0
        out[s:s + valid] += y * w
        wsum[s:s + valid] += w
    return (out / np.maximum(wsum, 1e-9)).astype(np.float32)


@pytest.mark.parametrize("n", [5000, 8 * R44, 12 * R44, 21 * R44 + 123])
@pytest.mark.parametrize("fn", [lambda p: p, lambda p: np.tanh(3 * p) + 0.01 * np.arange(len(p)) / len(p)],
                         ids=["identity", "nonlinear"])
def test_streamed_overlap_add_equals_the_in_memory_one(tmp_path, n, fn):
    x = (0.3 * np.random.default_rng(0).standard_normal(n)).astype(np.float32)
    sf.write(str(tmp_path / "in.wav"), x, R44, subtype="FLOAT")
    seen = []
    analyze._ola_stream(fn, tmp_path / "in.wav", tmp_path / "out.wav", seen.append, lambda: False)
    y = sf.read(str(tmp_path / "out.wav"), dtype="float32")[0]
    assert len(y) == n and np.abs(y - ola_in_memory(fn, x, 8 * R44, 4 * R44)).max() < 1e-6
    assert seen[-1] == 1 and seen == sorted(seen)


def test_streamed_overlap_add_stops_within_one_window_of_a_cancel(tmp_path):
    sf.write(str(tmp_path / "in.wav"), np.zeros(60 * R44, np.float32), R44, subtype="FLOAT")
    calls, stop = [], threading.Event()

    def fn(p):
        calls.append(1)
        if len(calls) == 3:
            stop.set()
        return p
    with pytest.raises(rpc.RpcError) as e:
        analyze._ola_stream(fn, tmp_path / "in.wav", tmp_path / "out.wav", lambda f: None, stop.is_set)
    assert e.value.code == "cancelled" and len(calls) == 3


def test_streamed_overlap_add_of_a_stereo_file_keeps_both_channels(tmp_path):
    n = 21 * R44 + 123
    x = (0.3 * np.random.default_rng(0).standard_normal((n, 2))).astype(np.float32)
    sf.write(str(tmp_path / "in.wav"), x, R44, subtype="FLOAT")
    shapes = []

    def fn(p):
        shapes.append(p.shape)
        return p * np.array([0.5, 0.25], np.float32)
    analyze._ola_stream(fn, tmp_path / "in.wav", tmp_path / "out.wav", lambda f: None, lambda: False)
    y = sf.read(str(tmp_path / "out.wav"), dtype="float32")[0]
    assert y.shape == (n, 2) and np.abs(y - x * [0.5, 0.25]).max() < 1e-6
    assert set(shapes) == {(8 * R44, 2)}


def test_decode_to_stereo_keeps_two_channels_and_upmixes_mono(tmp_path):
    t = np.arange(2 * R44) / R44
    left, right = 0.3 * np.sin(2 * np.pi * 220 * t), 0.2 * np.sin(2 * np.pi * 330 * t)
    sf.write(str(tmp_path / "stereo.wav"), np.stack([left, right], 1), R44, subtype="PCM_16")
    sf.write(str(tmp_path / "mono.wav"), left, R44, subtype="PCM_16")
    y = sf.read(str(tmp_path / "stereo.wav"), dtype="float32")[0]
    assert analyze._decode(tmp_path / "stereo.wav", tmp_path / "a.wav", lambda: False, channels=2) == 2.0
    assert analyze._decode(tmp_path / "mono.wav", tmp_path / "b.wav", lambda: False, channels=2) == 2.0
    a, rate = sf.read(str(tmp_path / "a.wav"), dtype="float32")
    b = sf.read(str(tmp_path / "b.wav"), dtype="float32")[0]
    assert rate == R44 and a.shape == b.shape == (2 * R44, 2)
    assert np.abs(a - y).max() < 1e-6  # the two channels as they were
    # ffmpeg's upmix of mono gives each channel the source at -3 dB: BS.1770 loudness is unchanged
    assert np.array_equal(b[:, 0], b[:, 1]) and np.abs(b[:, 0] - left / np.sqrt(2)).max() < 1e-4


def test_sound_that_starts_after_the_picture_keeps_its_delay(tmp_path):
    """A video whose sound starts 1 s after its picture decodes with that second of silence first, so a dub lines up
    with the picture instead of running 1 s early."""
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=3",
                    "-itsoffset", "1", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-map", "0:v", "-map",
                    "1:a", "-c:v", "mpeg4", "-c:a", "aac", str(tmp_path / "late.mp4")], check=True)
    seconds = analyze._decode(tmp_path / "late.mp4", tmp_path / "input.wav", lambda: False, channels=2)
    x, rate = sf.read(str(tmp_path / "input.wav"))
    rms = lambda a, b: np.sqrt(np.mean(x[int(a * rate):int(b * rate)] ** 2))  # noqa: E731
    assert 2.9 < seconds < 3.1 and rms(0, 0.95) < 1e-3 and rms(1.05, 2.9) > 0.03


# --- speakers, units, scores, assembly ---------------------------------------------------------------------------

def test_speakers_are_ranked_by_talk_time_and_a_speaker_under_1_s_is_dropped():
    turns, talk = analyze._speakers([(0, 2, 7), (3, 9, 2), (9.5, 10, 7), (11, 11.8, 4), (12, 13, 2)])
    assert talk == {1: 7, 2: 2.5}
    assert turns == [(0, 2, 2), (3, 9, 1), (9.5, 10, 2), (12, 13, 1)]


def test_transcript_segments_go_to_the_speaker_they_overlap_most():
    turns = [(0, 5, 1), (4, 10, 2)]
    assert analyze._owner(3, 6, turns) == 1 and analyze._owner(4.5, 9, turns) == 2
    assert analyze._owner(11, 12, turns) is None


def frames(*runs, total):
    """A speech-frame mask from (start, end) seconds."""
    m = np.zeros(int(total * 16000) // stt.FRAME, bool)
    for s, e in runs:
        m[int(s * 16000) // stt.FRAME:int(e * 16000) // stt.FRAME] = True
    return m


def test_units_keep_clear_of_other_speakers_split_at_pauses_and_are_1_to_12_s():
    turns = [(0, 20, 1), (8, 9, 2)]
    speech = frames((0.5, 3), (3.1, 5), (5.6, 7.9), (9.1, 9.6), (10, 25), total=30)
    units = analyze._units(1, turns, speech, 30 * 16000)
    got = [(u["start"], u["end"], u["region"]) for u in units]
    # 0.5-5 is one unit (0.1 s pause), 5.6-7.9 stops 0.3 s before speaker 2, 9.3-9.6 is under 1 s, and
    # 10-25 ends with speaker 1's turn at 20; each keeps 0.05 s before and 0.1 s after its speech
    want = [(0.45, 5.1, 0), (5.55, 7.7, 0), (9.95, 20, 1)]
    assert [g[2] for g in got] == [w[2] for w in want]
    assert np.allclose([g[:2] for g in got], [w[:2] for w in want], atol=0.04)
    # past 12 s: split at the longest pause inside, else in the middle
    long = analyze._units(1, [(0, 30, 1)], frames((1, 15), (15.4, 29), total=30), 30 * 16000)
    assert len(long) == 4 and all(6 <= u["end"] - u["start"] <= 12.15 for u in long)
    # a split pads neither half at the cut: they meet there, so a pick of both is valid
    halves = analyze._units(1, [(0, 30, 1)], frames((0, 7), (7.1, 14), total=30), 30 * 16000)
    assert len(halves) == 2 and halves[0]["end"] == halves[1]["start"]
    analyze._check_spans([[u["start"], u["end"]] for u in halves], 30)


def test_unit_score_is_a_weighted_geometric_mean_floored_at_0_05():
    best = {"bg_snr_db": 40, "floor_gap_db": 70, "purity": 0.9, "pause_ratio": 0.1, "rate_outlier": 0,
            "offset_drop_db": 70}
    assert analyze.unit_score(best) == pytest.approx(1.0)
    noisy = dict(best, bg_snr_db=-10)
    assert analyze.unit_score(noisy) == pytest.approx(0.05 ** (0.25 / 0.9))
    assert analyze.unit_score(dict(best, bg_snr_db=15)) == pytest.approx(0.5 ** (0.25 / 0.9))


@pytest.mark.parametrize("signal, middle, weight", [
    ("bg_snr_db", 15, "bg"), ("floor_gap_db", 37.5, "floor"), ("purity", 0.625, "purity"),
    ("pause_ratio", 0.5, "pause"), ("rate_outlier", 0.5, "rate"), ("offset_drop_db", 35, "reverb")])
def test_each_sub_score_ramps_over_its_measured_range(signal, middle, weight):
    best = {"bg_snr_db": 40, "floor_gap_db": 70, "purity": 0.9, "pause_ratio": 0.1, "rate_outlier": 0,
            "offset_drop_db": 70}
    # halfway along its ramp a sub-score is 0.5, everything else 1
    assert analyze.unit_score(dict(best, **{signal: middle})) == pytest.approx(0.5 ** (analyze.WEIGHTS[weight] / 0.9))


@pytest.mark.parametrize("length, purity, sims, reason", [
    (1.9, 0.9, {1: 0.95, 2: 0.2}, "short"), (5, 0.45, {1: 0.95, 2: 0.2}, "purity"),
    (5, 0.9, {1: 0.70, 2: 0.2}, "speaker_check"), (5, 0.9, {1: 0.80, 2: 0.85}, "other_speaker"),
    (5, 0.9, {1: 0.80, 2: 0.6}, None), (5, 0.45, {1: 0.70, 2: 0.85}, "purity")])  # only the first failing gate
def test_a_unit_is_gated_by_length_purity_and_cam_plus_plus(length, purity, sims, reason):
    assert analyze._gate(length, purity, sims, 1) == reason


@pytest.mark.parametrize("length, purity, sims, fields", [
    (5, 0.9, {1: 0.80, 2: 0.6}, {"passed": True}),
    (1.9, 0.9, {1: 0.95, 2: 0.2}, {"passed": False, "reason": "short", "only_short": True}),
    (1.9, 0.45, {1: 0.95, 2: 0.2}, {"passed": False, "reason": "short"}),  # also impure: not only short
    (1.9, 0.9, {1: 0.80, 2: 0.85}, {"passed": False, "reason": "short"}),  # more like someone else
    (5, 0.45, {1: 0.95, 2: 0.2}, {"passed": False, "reason": "purity"})])
def test_a_short_unit_that_passes_every_other_check_says_so(length, purity, sims, fields):
    # Dub's fallback reference may use it: a minor speaker often talks only in short sentences
    assert analyze._verdict(length, purity, sims, 1) == fields


def unit(start, end, score=0.8, passed=True, region=0, bg=30):
    return {"start": start, "end": end, "score": score, "passed": passed, "region": region, "bg_snr_db": bg}


def test_assembly_takes_the_best_continuous_run_then_fills_to_10_s():
    units = [unit(0, 4, 0.9), unit(4.2, 8, 0.9), unit(9, 12, 0.5, region=1, bg=10), unit(13, 16, 0.6, region=2, bg=10),
             unit(17, 20, 0.95, passed=False, region=3)]
    got = [(u["start"], u["end"]) for u in analyze.assemble(units)]
    assert got == [(0, 4), (4.2, 8), (13, 16)]  # head 7.8 s, then the best other passing unit; failed never


def test_assembly_extends_past_10_s_only_with_clean_strong_units_up_to_20_s():
    units = [unit(0, 6, 0.8), unit(7, 11, 0.75, region=1), unit(12, 16, 0.75, region=2, bg=20),
             unit(17, 21, 0.70, region=3), unit(22, 28, 0.79, region=4), unit(30, 35, 0.6, region=5)]
    got = [(u["start"], u["end"]) for u in analyze.assemble(units)]
    # head 0-6 (best mean, 6 s), fill: 22-28 (best other); then 7-11 (bg 30, 0.75 >= 0.72); 12-16 has bg 20,
    # 17-21 scores under 0.72, and 30-35 would pass 20 s
    assert got == [(0, 6), (22, 28), (7, 11)]
    assert 10 <= analyze._length(analyze.assemble(units)) <= 20


def test_assembly_puts_the_best_continuous_run_first():
    # the voice models condition on the reference's first 6 s (T3) and 10 s (S3Gen): those must be the head
    units = [unit(0, 3, 0.60, region=0, bg=10), unit(5, 11, 0.95, region=1), unit(20, 24, 0.55, region=2, bg=10)]
    got = [(u["start"], u["end"]) for u in analyze.assemble(units)]
    assert got == [(5, 11), (0, 3), (20, 24)]


def test_assembly_never_goes_past_20_s_and_skips_dropped_units():
    units = [unit(0, 12, 0.9), unit(13, 25, 0.9, region=1), unit(26, 30, 0.5, region=2)]
    assert [(u["start"], u["end"]) for u in analyze.assemble(units)] == [(0, 12)]  # 12 s: nothing to fill
    assert [(u["start"], u["end"]) for u in analyze.assemble(units, {(0, 12)})] == [(13, 25)]
    units[2]["score"] = 0.9
    assert [(u["start"], u["end"]) for u in analyze.assemble(units)] == [(0, 12), (26, 30)]  # 13-25: past 20 s
    assert analyze.assemble([unit(0, 5, passed=False)]) == []


# --- the whole job (fake models) ---------------------------------------------------------------------------------

def test_a_finished_analysis_ranks_speakers_scores_their_units_and_labels_the_transcript(done, dirs):
    assert done["duration_s"] == pytest.approx(LENGTH, abs=0.01) and done["clipped"] is False
    assert done["stage"] == "score" and done["progress"] == 1 and done["language"] == "en"
    a, b = done["speakers"]  # the ghost speaker (0.4 s) is dropped; A talks most, so A is first (preselected)
    assert (a["id"], b["id"]) == (1, 2)
    assert a["talk_s"] == pytest.approx(24.5, abs=0.1) and b["talk_s"] == pytest.approx(9, abs=0.1)
    assert a["enough"] and not b["enough"]  # B's clean speech totals under 10 s
    assert 0 < a["quality"] <= 100 and a["language"] == "en"
    assert all(inside((u["start"], u["end"]), spans("A")) for u in a["units"])
    assert all(inside((u["start"], u["end"]), spans("B")) for u in b["units"])
    assert all(u["passed"] and "reason" not in u for u in a["units"]) and len(a["units"]) == 4
    assert len(a["snippets"]) == 3 and all(s["end"] - s["start"] <= 6 for s in a["snippets"])
    assert [s["speaker"] for s in done["transcript"]] == [1, 2, 1, 2, 1, 2, 1]
    folder = dirs.renders / "analyses" / done["id"]
    assert sorted(p.name for p in folder.iterdir()) == ["analysis.json", "stem.wav"]  # upload and mixture gone


def test_auto_pick_is_10_to_20_s_of_the_chosen_speaker_at_minus_27_lufs(done, dirs, fakes):
    p = result("analyze.pick", id=done["id"], speaker=1)
    assert 10 <= p["duration_s"] <= 20 and p["warnings"] == []
    assert all(inside(u, spans("A")) for u in p["units"])
    assert len(fakes.unit_calls) == len(p["units"])  # Whisper heard each chosen unit once
    x, rate = sf.read(str(dirs.renders / "analyses" / done["id"] / "pick.wav"))
    assert rate == R44 and len(x) / rate == pytest.approx(p["duration_s"], abs=0.01)
    assert analyze._lufs(x, rate) == pytest.approx(-27, abs=0.5)
    assert result("analyze.get", id=done["id"])["pick"] == {"speaker": 1, "units": p["units"]}


def test_auto_pick_drops_a_unit_whisper_hears_badly_and_refills(done, fakes):
    first = result("analyze.pick", id=done["id"], speaker=1)["units"]
    bad = first[0]
    fakes.unit_calls.clear()
    calls = []

    def heard(x16):
        calls.append(1)
        return {"language": "de" if len(calls) == 1 else "en", "text": "Hallo.", "avg_logprob": -0.3,
                "compression": 1.0}
    fakes.heard = heard
    again = result("analyze.pick", id=done["id"], speaker=1)
    assert bad not in again["units"] and 10 <= again["duration_s"] <= 20


@pytest.mark.parametrize("heard", [{"avg_logprob": -1.5}, {"compression": 2.6}, {"text": "♪ ♪"},
                                   {"text": "♪ We sang about the garden chair ♪"}, {"language": "fr"}])
def test_auto_pick_refuses_when_whisper_hears_every_unit_badly(done, fakes, heard):
    fakes.heard = lambda x: {"language": "en", "text": "Hi.", "avg_logprob": -0.3, "compression": 1.0} | heard
    assert call("analyze.pick", id=done["id"], speaker=1)["error"]["code"] == "not_enough_speech"


def test_a_speaker_without_enough_clean_speech_cannot_be_auto_picked(done):
    assert call("analyze.pick", id=done["id"], speaker=2)["error"]["code"] == "not_enough_speech"


def test_another_voice_inside_a_speakers_turn_fails_purity_and_never_reaches_the_auto_pick(dirs, fakes):
    # B speaks 2.0-5.5 s inside A's first turn, which the diarizer still gives to A: the whole unit sounds mostly like A
    # (its CAM++ check passes), but its worst 3 s window is all B
    audio = [("A", 0.5, 2.0), ("B", 2.0, 5.5), ("A", 5.5, 7.0)] + CONVERSATION[1:]
    a = finished(start(dirs, conversation(dirs.renders / "src.wav", turns=audio)))
    assert a["status"] == "done", a
    units = a["speakers"][0]["units"]
    mixed = [u for u in units if u["start"] < 5.5 and u["end"] > 2.0]
    assert [u.get("reason") for u in mixed] == ["purity"]
    assert all(u["passed"] for u in units if u not in mixed)
    p = result("analyze.pick", id=a["id"], speaker=1)
    assert not [u for u in p["units"] if u[0] < 5.5 and u[1] > 2.0]


def by_pitch(x16):
    """'en' for A's voice (150 Hz), 'es' for B's (300 Hz)."""
    e = pitch_embed(x16)
    return "es" if e[1] > e[0] else "en"


def test_each_speaker_gets_the_language_they_speak_and_their_transcript_lines_in_it(dirs, fakes, monkeypatch):
    # A speaks English, B Spanish; Whisper left to itself would hear the file as Spanish (its densest 30 s, say)
    monkeypatch.setattr(analyze, "_language", by_pitch)
    passes = []

    def transcribe(audio, language="auto", progress=None, cancelled=None):
        passes.append(language)
        lang = "es" if language == "auto" else language
        return {"language": lang, "duration_s": len(audio) / 16000, "text": "", "segments": [
            {"start": s, "end": e, "text": f" turn {i} in {lang}"} for i, (w, s, e) in enumerate(CONVERSATION)]}
    monkeypatch.setattr(stt, "transcribe", transcribe)
    fakes.heard = lambda x16: {"language": by_pitch(x16), "text": "Hi.", "avg_logprob": -0.3, "compression": 1.0}
    a = finished(start(dirs))
    assert a["status"] == "done", a
    assert [s["language"] for s in a["speakers"]] == ["en", "es"] and a["language"] == "en"  # the main talker's
    assert sorted(passes) == ["en", "es"]
    assert [s["text"] for s in a["transcript"]] == [f" turn {i} in {'en' if w == 'A' else 'es'}"
                                                    for i, (w, s, e) in enumerate(CONVERSATION)]
    p = result("analyze.pick", id=a["id"], speaker=1)  # the main talker's English units pass the language check
    assert 10 <= p["duration_s"] <= 20


def test_one_language_means_one_transcription(dirs, fakes, monkeypatch):
    passes = []
    transcribe = fakes.transcribe
    monkeypatch.setattr(stt, "transcribe", lambda audio, language, *a: passes.append(language) or transcribe(audio, language, *a))
    assert finished(start(dirs))["status"] == "done" and passes == ["en"]


def test_an_auto_pick_whose_page_is_gone_stops_between_whisper_checks(done, fakes):
    out, gone = [], threading.Event()

    def heard(x16):
        gone.set()  # the page closes while Whisper checks the first unit
        return {"language": "en", "text": "Hi.", "avg_logprob": -0.3, "compression": 1.0}
    fakes.heard = heard
    rpc.handle({"id": "1", "method": "analyze.pick", "params": {"id": done["id"], "speaker": 1}},
               send=out.append, cancelled=gone.is_set)
    assert out[-1]["error"]["code"] == "cancelled" and len(fakes.unit_calls) == 1


def test_an_auto_pick_waiting_for_another_pick_says_so(done, fakes):
    gate, inside, out = threading.Event(), threading.Event(), []

    def heard(x16):
        inside.set()
        assert gate.wait(10)
        return {"language": "en", "text": "Hi.", "avg_logprob": -0.3, "compression": 1.0}
    fakes.heard = heard
    first = threading.Thread(target=call, args=("analyze.pick",), kwargs={"id": done["id"], "speaker": 1})
    first.start()
    try:
        assert inside.wait(10)
        second = threading.Thread(target=rpc.handle, args=({"id": "2", "method": "analyze.pick",
                                                            "params": {"id": done["id"], "speaker": 1}},),
                                  kwargs={"send": out.append})
        second.start()
        assert wait_for(lambda: out, 5) and out[0]["message"] == "Waiting for another choice of segments to finish"
    finally:
        gate.set()
    first.join(10)
    second.join(10)
    assert "result" in out[-1]

def test_the_user_can_pick_any_units_within_10_to_30_s(done):
    p = result("analyze.pick", id=done["id"], speaker=2, units=[[7.5, 11.2], [19.2, 22.4], [29.4, 32.1], [0.4, 2.0]])
    assert p["units"] == [[7.5, 11.2], [19.2, 22.4], [29.4, 32.1], [0.4, 2.0]]  # in the order given
    assert p["warnings"] == ["Some chosen segments didn't pass the checks."]  # 0.4-2.0 is speaker 1's


def test_a_pick_joins_its_segments_in_the_order_given_with_20_ms_crossfades(done, dirs):
    p = result("analyze.pick", id=done["id"], speaker=1, units=[[11.7, 18.0], [0.4, 7.0]])
    assert p["units"] == [[11.7, 18.0], [0.4, 7.0]]
    assert p["duration_s"] == pytest.approx(6.3 + 6.6 - 0.02, abs=1e-3)
    x = sf.read(str(dirs.renders / "analyses" / done["id"] / "pick.wav"), dtype="float32")[0]
    first = analyze._stem(dirs.renders / "analyses" / done["id"], 11.7, 12.7)
    assert np.corrcoef(x[:R44], first[:R44])[0, 1] > 0.99  # it starts with the segment given first


def test_join_is_a_20_ms_raised_cosine_crossfade():
    x = analyze._join([np.ones(R44, np.float32), np.zeros(R44, np.float32), np.ones(R44, np.float32)])
    n = int(0.02 * R44)
    assert len(x) == 3 * R44 - 2 * n
    assert np.allclose(x[R44 - n:R44], 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, n)), atol=1e-6)


@pytest.mark.parametrize("units, code", [
    ([[0.4, 7.0]], "too_short"), ([[0, 31]], "too_long"), ([[0, 8], [7, 15]], "bad_params"),
    ([[5, 2]], "bad_params"), ([[0, 99]], "bad_params"), ([["a", 3]], "bad_params"), ([], "bad_params"),
    ("0-10", "bad_params"), ([[0, 10 ** 30]], "bad_params"), ([[0, 10 ** 400]], "bad_params"),
    ([[True, 12]], "bad_params"), ([[0.4, 7.0], [7.00001, 7.00002], [11.7, 18.0]], "bad_params"),
    # tiny spans the 20 ms crossfade would swallow: counted as 29.1 s, the reference would run past 30 s
    ([[0.4, 15.9]] + [[15.95 + 0.005 * i, 15.951 + 0.005 * i] for i in range(98)] + [[16.5, 32.0]], "bad_params")])
def test_user_units_are_checked(done, units, code):
    assert call("analyze.pick", id=done["id"], speaker=1, units=units)["error"]["code"] == code


def test_pick_of_an_unknown_speaker_or_analysis_is_not_found(done):
    assert call("analyze.pick", id=done["id"], speaker=9)["error"]["code"] == "not_found"
    assert call("analyze.pick", id=str(uuid.uuid4()), speaker=1)["error"]["code"] == "not_found"


def test_too_long_and_unreadable_files_end_the_job_with_an_error(dirs, fakes, monkeypatch, tmp_path):
    monkeypatch.setattr(analyze, "MAX_S", 30)
    assert finished(start(dirs))["error"]["code"] == "too_long"
    (tmp_path / "junk").write_bytes(b"not audio at all")
    a = finished(start(dirs, tmp_path / "junk"))
    assert (a["status"], a["error"]["code"]) == ("error", "unreadable_audio")
    assert [p.name for p in (dirs.renders / "analyses" / a["id"]).iterdir()] == ["analysis.json"]  # upload deleted


def test_cancel_stops_the_job_within_one_window(dirs, fakes):
    fakes.gate = threading.Event()
    aid = start(dirs)
    assert fakes.inside.wait(10)
    assert result("analyze.get", id=aid)["stage"] == "separate"
    assert result("analyze.cancel", id=aid) == {}
    fakes.gate.set()
    a = finished(aid, 5)
    assert a["status"] == "cancelled" and fakes.windows == 1
    assert sorted(p.name for p in (dirs.renders / "analyses" / aid).iterdir()) == ["analysis.json", "stem.wav"]


def test_one_analysis_at_a_time_the_next_waits_queued(dirs, fakes):
    fakes.gate = threading.Event()
    first = start(dirs)
    assert fakes.inside.wait(10)
    second = start(dirs)
    time.sleep(0.5)
    assert result("analyze.get", id=second)["status"] == "queued"
    assert result("analyze.get", id=first)["status"] == "running"
    listed = result("analyze.list")
    assert [a["id"] for a in listed] == [second, first] or {a["id"] for a in listed} == {first, second}
    assert all(a["file_name"] == "conversation.wav" for a in listed)
    fakes.gate.set()
    assert finished(first)["status"] == finished(second)["status"] == "done"


def test_a_queued_analysis_can_be_cancelled(dirs, fakes):
    fakes.gate = threading.Event()
    first = start(dirs)
    assert fakes.inside.wait(10)
    second = start(dirs)
    result("analyze.cancel", id=second)
    assert finished(second, 5)["status"] == "cancelled"
    assert result("analyze.get", id=first)["status"] == "running"


REAL_TRANSCRIBE = stt.transcribe  # before the fakes replace it


@pytest.mark.parametrize("lock, what", [(tts._lock, "Narrate"), (stt._lock, "a transcription")])
def test_an_analysis_waits_for_a_synthesis_or_transcription_says_so_and_can_be_cancelled(dirs, fakes, lock, what):
    tts._holder[0] = "narration"  # as the holder of tts._lock names itself
    assert lock.acquire(timeout=5)  # one is running
    try:
        aid = start(dirs)
        assert wait_for(lambda: result("analyze.get", id=aid).get("waiting") == f"Waiting for {what} to finish", 10)
        assert result("analyze.get", id=aid)["status"] == "running" and fakes.windows == 0
        result("analyze.cancel", id=aid)
        assert finished(aid, 5)["status"] == "cancelled" and fakes.windows == 0
    finally:
        lock.release()


def test_an_auto_pick_waits_for_a_synthesis_says_so_and_stops_when_its_page_is_gone(done, fakes):
    out, gone = [], threading.Event()
    tts._holder[0] = "narration"  # as the holder of tts._lock names itself
    assert tts._lock.acquire(timeout=5)
    try:
        t = threading.Thread(target=rpc.handle, args=({"id": "1", "method": "analyze.pick",
                                                         "params": {"id": done["id"], "speaker": 1}},),
                             kwargs={"send": out.append, "cancelled": gone.is_set})
        t.start()
        assert wait_for(lambda: any(m.get("message") == "Waiting for Narrate to finish" for m in out), 5)
        gone.set()
        t.join(5)
        assert out[-1]["error"]["code"] == "cancelled" and fakes.unit_calls == []
    finally:
        tts._lock.release()


def test_while_a_stage_runs_a_synthesis_or_transcription_waits_says_so_and_can_be_cancelled(dirs, fakes, monkeypatch):
    for m in tts.required_models("en"):
        (dirs.models / m).mkdir()
        (dirs.models / m / ".complete").touch()
    monkeypatch.setattr(tts, "_backend", lambda kind: pytest.fail("TTS loaded beside Kim"))
    fakes.gate = threading.Event()
    aid = start(dirs)
    assert fakes.inside.wait(10)  # Kim is separating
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
    waiters = [run(lambda: tts.synthesize("Hello.", "en", None, cancelled=stop.is_set, waiting=said.append)),
               run(lambda: REAL_TRANSCRIBE(syllables(3, 150, 16000), "en", lambda f, m: said.append(m), stop.is_set))]
    assert wait_for(lambda: said.count("Waiting for Analyze & Clone to finish") == 2, 5), said
    stop.set()
    for t in waiters:
        t.join(5)
    assert codes == ["cancelled", "cancelled"]
    fakes.gate.set()
    assert finished(aid)["status"] == "done"


def test_a_dub_stage_is_named_dub_to_narrate_transcribe_and_analyze(dirs, fakes, monkeypatch):
    for m in tts.required_models("en"):
        (dirs.models / m).mkdir()
        (dirs.models / m / ".complete").touch()
    monkeypatch.setattr(tts, "_backend", lambda kind: pytest.fail("TTS loaded beside a dub stage"))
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

    def held(*kind):
        """A stage of `kind` (an analysis if none) holding the models until released."""
        inside, leave = threading.Event(), threading.Event()

        def stage():
            with analyze._alone(lambda: False, lambda m: None, *kind):
                inside.set()
                leave.wait(10)
        t = threading.Thread(target=stage)
        t.start()
        assert inside.wait(5)
        return t, leave

    def stage(*kind):
        with analyze._alone(stop.is_set, said.append, *kind):
            pass
    dub, leave = held("another dub", "dub")
    waiters = [run(lambda: tts.synthesize("Hello.", "en", None, cancelled=stop.is_set, waiting=said.append)),
               run(lambda: REAL_TRANSCRIBE(syllables(3, 150, 16000), "en", lambda f, m: said.append(m), stop.is_set)),
               run(stage)]
    assert wait_for(lambda: said.count("Waiting for Dub to finish") == 3, 5), said
    stop.set()
    for t in waiters:
        t.join(5)
    assert codes == ["cancelled"] * 3
    leave.set()
    dub.join(5)

    said.clear(), stop.clear()
    analysis, leave = held()
    waiter = run(lambda: stage("another dub", "dub"))
    assert wait_for(lambda: said == ["Waiting for Analyze & Clone to finish"], 5), said
    stop.set()
    waiter.join(5)
    leave.set()
    analysis.join(5)


def test_a_stage_waiting_for_the_model_leaves_dictation_free_and_names_each_holder():
    """A stage that only waits for the model (a long conversion ahead of it) holds nothing Dictate or Clone's check
    looks at: both answered busy for the rest of the conversion. Its waiting text follows the model from job to job."""
    said, stop, inside = [], threading.Event(), threading.Event()

    def stage():
        with analyze._alone(stop.is_set, said.append):
            inside.set()
    tts._holder[0] = "conversion"
    assert tts._lock.acquire(timeout=5)
    try:
        t = threading.Thread(target=stage)
        t.start()
        assert wait_for(lambda: said == ["Waiting for the Voice Changer to finish"], 5), said
        assert not models.analyzing.locked()
        tts._holder[0] = "design"  # the conversion is done; a design took the model first
        assert wait_for(lambda: said[-1:] == ["Waiting for Design to finish"], 5), said
    finally:
        tts._lock.release()
    t.join(5)
    assert inside.is_set() and said[-1] is None and not models.analyzing.locked()


def test_tts_and_whisper_leave_memory_before_each_stage_that_loads_a_model(dirs, fakes, monkeypatch):
    events = []
    kim, diarize, embedder = fakes.kim, analyze._diarize, analyze._embedder
    monkeypatch.setattr(tts, "_unload", lambda: events.append("tts out"))
    monkeypatch.setattr(analyze, "_free_whisper", lambda: events.append("whisper out"))
    monkeypatch.setattr(analyze, "_kim", lambda: events.append("kim") or kim())
    monkeypatch.setattr(analyze, "_diarize", lambda x: events.append("nemotron") or diarize(x))
    monkeypatch.setattr(analyze, "_embedder", lambda: events.append("cam++") or embedder())
    assert finished(start(dirs))["status"] == "done"
    for model in ("kim", "nemotron", "cam++"):
        i = events.index(model)
        assert events[i - 2:i] == ["tts out", "whisper out"], events


def test_scoring_stops_within_one_unit_of_a_cancel(monkeypatch):
    calls, stop = [], threading.Event()

    def embed(x):
        calls.append(1)
        stop.set()
        return pitch_embed(x)

    def progress(f):
        if stop.is_set():
            raise analyze._cancelled()
    monkeypatch.setattr(analyze, "_embedder", lambda: embed)
    x = np.zeros(int(LENGTH * 16000), np.float32)
    for who, s, e in CONVERSATION:
        x[int(s * 16000):int(s * 16000) + int((e - s) * 16000)] = syllables(e - s, 150 if who == "A" else 300, 16000)
    turns, talk = analyze._speakers([(s, e, RAW[w]) for w, s, e in CONVERSATION])
    with pytest.raises(rpc.RpcError) as e:
        analyze._score(x, x, turns, talk, [], {1: "en", 2: "en"}, progress)
    assert e.value.code == "cancelled" and len(calls) == 1


def test_delete_moves_a_finished_analysis_to_the_trash(done, dirs):
    assert result("analyze.delete", id=done["id"]) == {}
    assert call("analyze.get", id=done["id"])["error"]["code"] == "not_found"
    assert [p.name for p in dirs.trash.iterdir()] == [f"analysis-{done['id']}"]


def test_delete_of_a_running_analysis_stops_it_then_trashes_it(dirs, fakes):
    fakes.gate = threading.Event()
    aid = start(dirs)
    assert fakes.inside.wait(10)
    result("analyze.delete", id=aid)
    fakes.gate.set()
    assert wait_for(lambda: not analyze._jobs._live, 5)
    assert not (dirs.renders / "analyses" / aid).exists()
    assert [p.name for p in dirs.trash.iterdir()] == [f"analysis-{aid}"]


def test_a_running_analysis_moved_to_the_trash_leaves_the_list_at_once(dirs, fakes):
    fakes.gate = threading.Event()
    aid = start(dirs)
    assert fakes.inside.wait(10)
    result("analyze.delete", id=aid)  # its thread moves it once Kim's window ends
    assert [a["id"] for a in result("analyze.list")] == []


def test_whisper_leaves_memory_when_the_transcribe_stage_fails(dirs, fakes, monkeypatch):
    events = []
    monkeypatch.setattr(analyze, "_free_whisper", lambda: events.append("whisper out"))

    def transcribe(*args):
        events.append("whisper in")
        raise RuntimeError("the GPU said no")
    monkeypatch.setattr(stt, "transcribe", transcribe)
    assert finished(start(dirs))["error"]["code"] == "internal"
    assert "whisper out" in events[events.index("whisper in"):], events


def test_kim_leaves_memory_once_a_cancelled_job_ends(dirs, fakes, monkeypatch):
    weights, seen, kim = [type("Weights", (), {})()], [], fakes.kim  # stands in for Kim's weights
    alive = weakref.ref(weights[0])

    def fake_kim():
        m, fn = weights.pop(), kim()  # from here only the window function holds the weights
        return lambda piece: (m, fn(piece))[1]
    monkeypatch.setattr(analyze, "_kim", fake_kim)
    # what MLX can give back each time its cache is cleared: nothing while Kim is still referenced
    monkeypatch.setattr(analyze, "_free_mlx", lambda: seen.append(gc.collect() >= 0 and alive() is not None))
    fakes.gate = threading.Event()
    aid = start(dirs)
    assert fakes.inside.wait(10)
    result("analyze.cancel", id=aid)
    fakes.gate.set()
    assert finished(aid, 5)["status"] == "cancelled"
    assert wait_for(lambda: alive() is None and seen and seen[-1] is False, 5), seen


def test_a_job_the_server_stopped_reads_as_interrupted(dirs):
    folder = analyze.new_folder()
    (folder / "analysis.json").write_text(json.dumps({"id": folder.name, "created_at": "2026-12-23T00:00:00Z",
                                                      "file_name": "a.mp4", "status": "running"}))
    a = result("analyze.get", id=folder.name)
    assert (a["status"], a["error"]["code"]) == ("error", "interrupted")
    assert result("analyze.list")[0]["status"] == "error"


@pytest.mark.parametrize("bad", ["../x", "nope", str(uuid.uuid4()), str(uuid.uuid4()).upper(), None, 3])
def test_unknown_or_malformed_ids_are_not_found(dirs, bad):
    for method in ("analyze.get", "analyze.cancel", "analyze.delete"):
        assert call(method, id=bad)["error"]["code"] == "not_found"


def test_analyses_older_than_7_days_go_to_the_trash(dirs):
    old, recent = analyze.new_folder(), analyze.new_folder()
    for folder, days in ((old, 8), (recent, 1)):
        (folder / "analysis.json").write_text("{}")
        os.utime(folder, (time.time() - days * 86400,) * 2)
    analyze.trash_old()
    assert [p.name for p in (dirs.renders / "analyses").iterdir()] == [recent.name]
    assert [p.name for p in dirs.trash.iterdir()] == [f"analysis-{old.name}"]


def test_server_start_trashes_cut_short_uploads_and_clears_what_interrupted_jobs_left(dirs):
    cut, stopped, kept = analyze.new_folder(), analyze.new_folder(), analyze.new_folder()
    (cut / "upload").write_bytes(b"half a file")  # the engine stopped during the upload: no analysis.json
    for folder, status, files in ((stopped, "running", ("upload", "mix.wav", "stem.wav")),
                                  (kept, "done", ("stem.wav",))):
        (folder / "analysis.json").write_text(json.dumps({"id": folder.name, "status": status}))
        for name in files:
            (folder / name).write_bytes(b"x")
    analyze.trash_old()
    assert [p.name for p in dirs.trash.iterdir()] == [f"analysis-{cut.name}"]
    assert sorted(p.name for p in stopped.iterdir()) == ["analysis.json", "stem.wav"]
    assert sorted(p.name for p in kept.iterdir()) == ["analysis.json", "stem.wav"]


def test_dictation_is_busy_while_a_stage_runs(client, dirs, fakes):
    fakes.gate = threading.Event()
    start(dirs)
    assert fakes.inside.wait(10)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(bytes(32000))
    r = client.post("/api/stt", headers=SAME, content=buf.getvalue())
    assert r.status_code == 409 and r.json()["error"]["code"] == "busy"


def test_clip_pile_flags_a_clipped_recording(tmp_path):
    t = np.arange(10 * R44) / R44
    clean = 0.5 * np.sin(2 * np.pi * 220 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.3 * t))
    for name, x in (("clean", clean), ("clipped", np.clip(3 * clean, -0.5, 0.5))):
        sf.write(str(tmp_path / f"{name}.wav"), x.astype(np.float32), R44, subtype="FLOAT")
    assert analyze._clip_pile(tmp_path / "clean.wav") < analyze.CLIP_PILE < analyze._clip_pile(tmp_path / "clipped.wav")


# --- the HTTP routes ---------------------------------------------------------------------------------------------

@pytest.fixture
def client(web, dirs):
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        yield c


def post_file(client, path, name="conversation.wav"):
    with open(path, "rb") as f:
        return client.post("/api/analyze", headers=SAME, files={"file": (name, f, "audio/wav")})


def test_upload_starts_a_job_named_after_the_file(client, dirs, fakes):
    r = post_file(client, conversation(dirs.renders / "src.wav"), "Our talk.mp4")
    assert r.status_code == 201
    a = finished(r.json()["id"])
    assert a["status"] == "done" and a["file_name"] == "Our talk.mp4"


def test_upload_is_refused_with_409_naming_the_missing_models(client, dirs, fakes):
    (dirs.models / analyze.KIM / ".complete").unlink()
    (dirs.models / analyze.CAMPP / ".complete").unlink()
    r = post_file(client, conversation(dirs.renders / "src.wav"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "model_missing"
    assert models.MANIFEST[analyze.KIM].name in r.json()["error"]["message"]
    assert models.MANIFEST[analyze.CAMPP].name in r.json()["error"]["message"]
    assert not (dirs.renders / "analyses").exists() or list((dirs.renders / "analyses").iterdir()) == []


def test_upload_needs_our_origin(client, dirs, fakes):
    with open(conversation(dirs.renders / "src.wav"), "rb") as f:
        r = client.post("/api/analyze", headers={"Origin": "http://evil.example"}, files={"file": ("a.wav", f)})
    assert r.status_code == 403


def test_upload_without_a_file_leaves_nothing(client, dirs, fakes):
    r = client.post("/api/analyze", headers=SAME, data={"name": "x"})
    assert r.status_code == 400 and list((dirs.renders / "analyses").iterdir()) == []


def test_an_upload_whose_job_cannot_be_recorded_leaves_nothing(web, dirs, fakes, monkeypatch):
    write = analyze._jobs.write

    def disk_full(folder, a):  # the upload used the last free space
        if a.get("status") == "queued":
            raise OSError(28, "No space left on device")
        write(folder, a)
    monkeypatch.setattr(analyze._jobs, "write", disk_full)
    with TestClient(server.create_app(PORT), base_url=BASE, raise_server_exceptions=False) as c:
        r = post_file(c, conversation(dirs.renders / "src.wav"))
    assert r.status_code == 500
    assert list((dirs.renders / "analyses").iterdir()) == [] and analyze._jobs._live == {}


def test_snippet_audio_is_cut_from_the_stem(client, done):
    r = client.get(f"/api/analyze/{done['id']}/audio", params={"start": 1, "end": 3.5})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    with wave.open(io.BytesIO(r.content)) as w:
        assert w.getnframes() == int(2.5 * R44) and w.getframerate() == R44


@pytest.mark.parametrize("params", [{"start": 0, "end": 31}, {"start": 3, "end": 2}, {"start": -1, "end": 2},
                                    {"start": 30, "end": 39}, {"start": "x", "end": 2}, {"start": "nan", "end": 2},
                                    {}])
def test_snippet_audio_range_is_checked(client, done, params):
    assert client.get(f"/api/analyze/{done['id']}/audio", params=params).status_code == 404


@pytest.mark.parametrize("path", ["/api/analyze/..%2F..%2Fetc/audio?start=0&end=1", "/api/analyze/nope/pick.wav",
                                  f"/api/analyze/{uuid.uuid4()}/audio?start=0&end=1"])
def test_audio_routes_404_for_bad_ids(client, done, path):
    assert client.get(path).status_code == 404


def test_pick_wav_is_served_once_picked(client, done):
    assert client.get(f"/api/analyze/{done['id']}/pick.wav").status_code == 404
    result("analyze.pick", id=done["id"], speaker=1)
    r = client.get(f"/api/analyze/{done['id']}/pick.wav")
    assert r.status_code == 200 and r.content[:4] == b"RIFF"


def save(client, aid, **body):
    """Saves as the page does, naming the pick it shows: the latest unless `speaker` and `units` say otherwise."""
    shown = call("analyze.get", id=aid).get("result", {}).get("pick") or {}
    return client.post(f"/api/analyze/{aid}/save", headers=SAME,
                       json={"name": "Speaker one", "languages": ["en"], "consent": True, **shown} | body)


MINE = [[0.4, 2.0], [7.5, 11.2], [19.2, 22.4], [29.4, 32.1]]  # 12 s of the user's own choice


def test_save_refuses_a_pick_other_than_the_one_the_page_shows(client, done, dirs):
    shown = result("analyze.pick", id=done["id"], speaker=1)
    other = result("analyze.pick", id=done["id"], speaker=2, units=MINE)
    r = save(client, done["id"], speaker=1, units=shown["units"])  # another tab picked speaker 2 since
    assert r.status_code == 409 and r.json()["error"]["code"] == "pick_changed"
    assert list(dirs.voices.iterdir()) == []
    assert save(client, done["id"], speaker=2, units=other["units"]).status_code == 201


def test_a_pick_nobody_waits_for_leaves_the_current_one(done):
    shown = result("analyze.pick", id=done["id"], speaker=1)
    out = []  # the page that asked was closed before it finished
    rpc.handle({"id": "1", "method": "analyze.pick", "params": {"id": done["id"], "speaker": 2, "units": MINE}},
               send=out.append, cancelled=lambda: True)
    assert out[-1]["error"]["code"] == "cancelled"
    assert result("analyze.get", id=done["id"])["pick"] == {"speaker": 1, "units": shown["units"]}


def test_save_puts_the_pick_in_the_library_as_an_uploaded_voice(client, done, dirs):
    assert save(client, done["id"]).status_code == 409  # nothing picked yet
    p = result("analyze.pick", id=done["id"], speaker=1)
    r = save(client, done["id"])
    assert r.status_code == 201, r.text
    v = r.json()
    assert (v["source"], v["name"], v["languages"], v["consent"]["kind"]) == ("uploaded", "Speaker one", ["en"],
                                                                             "attestation")
    assert v["duration_s"] == pytest.approx(p["duration_s"], abs=0.1)
    assert (dirs.voices / v["id"] / "reference.wav").is_file()


@pytest.mark.parametrize("consent", [False, None, "true", 1])
def test_save_needs_the_permission_tick(client, done, dirs, consent):
    result("analyze.pick", id=done["id"], speaker=1)
    r = save(client, done["id"], consent=consent)
    assert r.status_code == 400 and r.json()["error"]["code"] == "consent_required"
    assert list(dirs.voices.iterdir()) == []


def test_save_checks_its_body_and_id(client, done):
    assert client.post(f"/api/analyze/{done['id']}/save", headers=SAME, content=b"[]").status_code == 400
    assert save(client, str(uuid.uuid4())).status_code == 404
    assert client.post(f"/api/analyze/{done['id']}/save", json={"consent": True}).status_code == 403  # no Origin


FIRST = "Speaker 1: A says turn 0.\n"


@pytest.mark.parametrize("fmt, first", [("txt", FIRST), ("srt", "1\n00:00:00,500 --> 00:00:07,000\n" + FIRST),
                                        ("vtt", "WEBVTT\n\n00:00:00.500 --> 00:00:07.000\n" + FIRST)])
def test_transcript_exports_with_speaker_labels(client, done, fmt, first):
    r = client.get(f"/api/analyze/{done['id']}/transcript", params={"format": fmt})
    assert r.status_code == 200 and r.text.startswith(first)
    assert "Speaker 2: B says turn 1." in r.text
    assert f'filename="conversation.{fmt}"' in r.headers["content-disposition"]


def test_transcript_export_checks_the_format(client, done):
    assert client.get(f"/api/analyze/{done['id']}/transcript", params={"format": "pdf"}).status_code == 400
    assert client.get(f"/api/analyze/{uuid.uuid4()}/transcript", params={"format": "txt"}).status_code == 404


def test_main_trashes_old_analyses(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(analyze, "trash_old", lambda: called.append(1))
    monkeypatch.setattr(server.uvicorn, "Server", lambda config: types.SimpleNamespace(run=lambda: None,
                                                                                         started=True))
    for k, v in (("VS_MODELS_DIR", "m"), ("VS_VOICES_DIR", "v"), ("VS_RENDERS_DIR", "r")):
        monkeypatch.setenv(k, str(tmp_path / v))
    monkeypatch.setenv("VS_NO_BROWSER", "1")
    monkeypatch.setenv("VS_TRASH_DIR", str(tmp_path / "trash"))
    monkeypatch.setenv("HF_HUB_OFFLINE", os.environ.get("HF_HUB_OFFLINE", "0"))
    server.main()
    assert called == [1]


def test_a_second_start_leaves_the_running_engines_work_alone(monkeypatch, tmp_path):
    running, release = threading.Event(), threading.Event()
    runs = iter([lambda: running.set() or release.wait(10), lambda: None, lambda: None])
    monkeypatch.setattr(server.uvicorn, "Server", lambda config: types.SimpleNamespace(run=next(runs), started=True))
    for k, v in (("VS_MODELS_DIR", "m"), ("VS_VOICES_DIR", "v"), ("VS_RENDERS_DIR", "r"), ("VS_TRASH_DIR", "trash")):
        monkeypatch.setenv(k, str(tmp_path / v))
    monkeypatch.setenv("VS_NO_BROWSER", "1")
    monkeypatch.setenv("HF_HUB_OFFLINE", os.environ.get("HF_HUB_OFFLINE", "0"))
    first = threading.Thread(target=server.main)
    first.start()
    try:
        assert running.wait(10)
        # the first engine is analyzing a file and receiving an upload
        job, upload = analyze.new_folder(), analyze.new_folder()
        (job / "analysis.json").write_text(json.dumps({"id": job.name, "status": "running"}))
        for f in (job / "mix.wav", job / "stem.wav", upload / "upload"):
            f.write_bytes(b"x")
        server.main()  # the second start: it would then fail to bind the port
        assert sorted(p.name for p in job.iterdir()) == ["analysis.json", "mix.wav", "stem.wav"]
        assert [p.name for p in upload.iterdir()] == ["upload"]
    finally:
        release.set()
        first.join(10)
    server.main()  # alone again: what the first engine left is cleaned up
    assert sorted(p.name for p in job.iterdir()) == ["analysis.json", "stem.wav"] and not upload.exists()


# --- the real models (opt-in: VS_TEST_MODELS_DIR) ----------------------------------------------------------------

MAIN = ("Samantha", [
    "Welcome back to the workshop. Today I want to show you how I restore an old wooden chair from my grandmother. "
    "It sat in her kitchen for forty years, and you can see every one of them.",
    "First I take off the old finish with a gentle scraper. I work slowly along the grain so the wood is not torn. "
    "It took me about two evenings, mostly because of the carved back.",
    "Then I sand every surface by hand. A machine would round off the sharp edges that give the chair its character. "
    "One leg had a crack, so I glued in a small piece of matching oak.",
    "The joints were loose, so I cleaned out the old glue. Then I clamped them overnight and let them dry properly. "
    "Oil soaks into the wood and is easy to repair, where varnish would chip.",
    "For the finish I chose a simple oil. I put on three thin coats with a soft cloth, waiting a day between them. "
    "Thank you, and see you next week for the matching table."])
OTHER = ("Daniel", ["How long did all of that sanding take you, from start to finish?",
                    "Did you have to replace any of the wood, or was all of it still good enough?",
                    "Why did you choose an oil finish and not a varnish this time around?",
                    "It looks beautiful, honestly. I would love to try this on my own table at home.",
                    "Thank you for showing us all of this today, it was really interesting to watch."])


def real_models_dir():
    d = os.environ.get("VS_TEST_MODELS_DIR")
    return Path(d) if d and all((Path(d) / m / ".complete").exists() for m in analyze.MODELS) else None


@pytest.fixture
def real(tmp_path, monkeypatch):
    d = real_models_dir()
    if d is None or not shutil.which("say"):
        pytest.skip("set VS_TEST_MODELS_DIR to a models dir with the Analyze models and Whisper, on macOS")
    monkeypatch.setenv("VS_MODELS_DIR", str(d))  # read only
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    for k in ("renders", "voices", "trash"):
        (tmp_path / k).mkdir()
        monkeypatch.setenv(f"VS_{k.upper()}_DIR", str(tmp_path / k))
    return types.SimpleNamespace(voices=tmp_path / "voices")


SPANISH = ("Paulina", ["¿Cuánto tiempo te llevó lijar toda la silla, de principio a fin?",
                       "¿Tuviste que cambiar alguna pieza de madera, o todavía estaba bien?",
                       "¿Por qué elegiste un aceite y no un barniz esta vez?",
                       "Me encanta cómo quedó, de verdad. Quiero probarlo en la mesa de mi casa.",
                       "Gracias por enseñarnos todo esto hoy, fue muy interesante."])


def spoken(d, main, other):
    """main and other take turns (main first, 0.6 s apart) over a synthetic music bed: (path, truth, seconds,
    talk_s), truth = {"main"|"other": [(start, end), ...]}."""
    def said(voice, text, i):
        subprocess.run(["say", "-v", voice, "-o", str(d / f"{i}.aiff"), text], check=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(d / f"{i}.aiff"), "-ac", "1", "-ar",
                        str(R44), str(d / f"{i}.wav")], check=True)
        return sf.read(str(d / f"{i}.wav"), dtype="float32")[0]

    pieces, truth, t = [np.zeros(R44 // 2, np.float32)], {"main": [], "other": []}, 0.5
    order = [("main", 0), ("other", 0), ("main", 1), ("other", 1), ("main", 2), ("other", 2), ("main", 3),
             ("other", 3), ("main", 4), ("other", 4)]
    for i, (who, k) in enumerate(order):
        voice, lines = main if who == "main" else other
        x = said(voice, lines[k], i)
        x *= 0.25 / (np.abs(x).max() + 1e-9)
        nz = np.flatnonzero(np.abs(x) > 1e-3)
        truth[who].append((t + nz[0] / R44, t + nz[-1] / R44))
        pieces += [x, np.zeros(int(0.6 * R44), np.float32)]
        t += (len(x) + int(0.6 * R44)) / R44
    voices = np.concatenate(pieces)
    n = np.arange(len(voices)) / R44
    notes = 220 * 2 ** (np.array([0, 4, 7, 12, 7, 4]) / 12)
    melody = np.sin(2 * np.pi * np.cumsum(notes[(n * 2).astype(int) % 6]) / R44)
    bed = 0.03 * (melody + 0.5 * np.sin(2 * np.pi * 110 * n)) * (0.7 + 0.3 * np.sin(2 * np.pi * 0.25 * n))
    path = d / "talk.wav"
    sf.write(str(path), (voices + bed).astype(np.float32), R44, subtype="PCM_16")
    return types.SimpleNamespace(path=path, truth=truth, seconds=len(voices) / R44,
                                 talk_s={k: sum(e - s for s, e in v) for k, v in truth.items()})


def real_talk(tmp_path_factory, main, other):
    if real_models_dir() is None or not shutil.which("say"):
        pytest.skip("real-model fixtures need VS_TEST_MODELS_DIR (with the Analyze models) and macOS `say`")
    return spoken(tmp_path_factory.mktemp("talk"), main, other)


@pytest.fixture(scope="module")
def talk(tmp_path_factory):
    """A ~70 s two-person conversation read by two macOS voices over a synthetic music bed: the main talker has
    about 2/3 of the talk time."""
    t = real_talk(tmp_path_factory, MAIN, OTHER)
    assert 60 <= t.seconds <= 90 and 0.6 <= t.talk_s["main"] / sum(t.talk_s.values()) <= 0.75, t.talk_s
    return t


@pytest.fixture(scope="module")
def bilingual(tmp_path_factory):
    """As `talk`, but the main talker speaks English and the other Spanish."""
    t = real_talk(tmp_path_factory, ("Daniel", MAIN[1]), SPANISH)
    assert t.talk_s["main"] > 1.5 * t.talk_s["other"], t.talk_s
    return t


def overlaps(span, spans, slack=0.1):
    return any(span[0] < e - slack and s + slack < span[1] for s, e in spans)


@pytest.mark.model
def test_real_analysis_of_a_two_person_talk_finds_picks_and_saves_the_main_talker(real, web, talk, capsys):
    took = time.monotonic()
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        r = post_file(c, talk.path, "talk.wav")
        assert r.status_code == 201, r.text
        a = finished(r.json()["id"], 600)
        took = time.monotonic() - took
        assert a["status"] == "done", a
        assert len(a["speakers"]) == 2, [(s["id"], s["talk_s"]) for s in a["speakers"]]
        main = a["speakers"][0]  # preselected: most talk
        mine = sum(u["end"] - u["start"] for u in main["units"] if not overlaps((u["start"], u["end"]),
                                                                                  talk.truth["other"]))
        assert mine >= 0.9 * sum(u["end"] - u["start"] for u in main["units"])  # it is the main talker
        assert main["enough"] and main["language"] == "en" and main["quality"] > 0
        p = result("analyze.pick", id=a["id"], speaker=main["id"])
        assert 10 <= p["duration_s"] <= 20, p
        assert not [u for u in p["units"] if overlaps(u, talk.truth["other"], slack=0)], p
        assert any(s["text"].strip() for s in a["transcript"])
        txt = c.get(f"/api/analyze/{a['id']}/transcript", params={"format": "txt"}).text
        assert "Speaker 1: " in txt and "chair" in txt.lower()
        v = save(c, a["id"], name="Main talker")
        assert v.status_code == 201, v.text
        assert v.json()["source"] == "uploaded" and (real.voices / v.json()["id"] / "reference.wav").is_file()
    with capsys.disabled():
        print(f"\n{talk.seconds:.1f} s talk analysed in {took:.1f} s; speakers "
              f"{[(s['id'], s['talk_s'], s['quality']) for s in a['speakers']]}; pick {p}")


@pytest.mark.model
def test_real_analysis_gives_each_speaker_their_own_language(real, bilingual):
    a = finished(start(real, bilingual.path, "bilingual.wav"), 600)
    assert a["status"] == "done", a
    assert [s["language"] for s in a["speakers"]] == ["en", "es"] and a["language"] == "en", a["speakers"]
    p = result("analyze.pick", id=a["id"], speaker=1)  # the main talker's English passes the language check
    assert 10 <= p["duration_s"] <= 20, p
    theirs = " ".join(s["text"] for s in a["transcript"] if s["speaker"] == 2).lower()
    assert "madera" in theirs or "silla" in theirs, a["transcript"]  # transcribed in Spanish, not translated


OFFLINE = """
import json, shutil, sys, time
from voicestudio_engine import analyze
folder = analyze.new_folder()
shutil.copy(sys.argv[1], folder / "upload")
aid = analyze.start(folder, "talk.wav")
while analyze.get({"id": aid}, None)["status"] in ("queued", "running"):
    time.sleep(0.5)
a = analyze.get({"id": aid}, None)
p = analyze.pick({"id": aid, "speaker": 1}, None) if a["status"] == "done" else None
print(json.dumps({"status": a["status"], "error": a.get("error"), "speakers": len(a["speakers"]), "pick": p}))
"""


@pytest.mark.model
def test_real_analysis_works_with_the_network_blocked(real, talk, tmp_path):
    home = tmp_path / "home"  # nothing to reuse: no Hugging Face cache
    home.mkdir()
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ("NO_PROXY", "HF_HOME", "HF_HUB_CACHE", "XDG_CACHE_HOME")}
    env.update({k: "http://127.0.0.1:9" for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                                                  "http_proxy", "https_proxy", "all_proxy")})
    env.update(HOME=str(home), HF_HUB_OFFLINE="1")
    r = subprocess.run([sys.executable, "-c", OFFLINE, str(talk.path)], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert (out["status"], out["speakers"]) == ("done", 2), out
    assert 10 <= out["pick"]["duration_s"] <= 20
    assert [p for p in home.rglob("*") if "huggingface" in str(p).lower()] == []


def kim_in_memory(x44):
    """The spike's in-memory Kim (whole result in memory, stereo duplicate, channels averaged at the end)."""
    import mlx.core as mx
    from mlx_audio.sts.models.mel_roformer import MelRoFormer, MelRoFormerConfig
    model = MelRoFormer.from_pretrained(str(models.models_dir() / analyze.KIM), config=MelRoFormerConfig.kim_vocal_2())
    x = np.stack([x44, x44])
    n, chunk, hop = x.shape[1], 8 * R44, 4 * R44
    out, wsum = np.zeros_like(x), np.zeros(n, np.float32)
    win = np.hanning(chunk + 2)[1:-1].astype(np.float32)
    starts = list(range(0, max(1, n - chunk + hop), hop))
    for s in starts:
        piece = x[:, s:s + chunk]
        valid = piece.shape[1]
        y = model(mx.array(np.pad(piece, ((0, 0), (0, chunk - valid)))[None]))
        mx.eval(y)
        y = np.array(y.astype(mx.float32))[0, :, :valid]
        w = win[:valid].copy()
        if s == 0:
            w[:chunk // 2] = 1.0
        if s == starts[-1]:
            w[min(valid, chunk // 2):] = 1.0
        out[:, s:s + valid] += y * w
        wsum[s:s + valid] += w
    return (out / np.maximum(wsum, 1e-6)).mean(0)


@pytest.mark.model
def test_real_streamed_kim_matches_in_memory_kim(real, talk, tmp_path):
    x = sf.read(str(talk.path), dtype="float32")[0][:14 * R44]
    sf.write(str(tmp_path / "in.wav"), x, R44, subtype="FLOAT")
    analyze._separate(tmp_path / "in.wav", tmp_path / "out.wav", lambda f: None, lambda: False)
    y = sf.read(str(tmp_path / "out.wav"), dtype="float32")[0]
    ref = kim_in_memory(x)
    analyze._free_mlx()
    assert len(y) == len(x) and np.abs(y - ref).max() < 1e-6, np.abs(y - ref).max()
    assert np.abs(y).max() > 0.05  # the voice is there
