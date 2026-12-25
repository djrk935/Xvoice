import asyncio, contextlib, io, json, os, shutil, subprocess, sys, threading, time, types, uuid
from pathlib import Path
import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from voicestudio_engine import analyze, dub, jobs, models, narrate, rpc, server, stt, tts
from voicestudio_engine.rpc import RpcError
from test_analyze import CONVERSATION, LENGTH, RAW, conversation, pitch_embed
from test_server import BASE, FILE_PART, PORT, SAME, raw_post, web  # noqa: F401 (fixtures)

R44, R24 = 44100, 24000
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
# What a dub started before 2026-12-24 keeps in job.json, from the Dub form's consent box
OLD_CONSENT = {"text": "I have the right to re-voice the people in this file.", "date": "2026-12-23T10:00:00Z"}


@pytest.fixture(autouse=True)
def real_ffmpeg(monkeypatch):
    monkeypatch.delenv("VS_FFMPEG", raising=False)


def segment(start, texts, step=0.5, gaps=None):
    """A Whisper segment from `start` whose words (texts) last `step` s each; gaps: {word index: pause before it}."""
    words, t = [], start
    for i, w in enumerate(texts):
        t += (gaps or {}).get(i, 0)
        words.append({"start": round(t, 3), "end": round(t + step, 3), "word": w})
        t += step
    return {"start": words[0]["start"], "end": words[-1]["end"], "text": "".join(texts).strip(), "words": words}


def spans(lines):
    return [(l["start"], l["end"]) for l in lines]


# --- lines --------------------------------------------------------------------------------------------------------

def test_a_speaker_change_inside_a_segment_splits_it_at_the_word_boundary():
    lines = dub.lines_from([segment(0, [f" w{i}" for i in range(12)])], [[0, 3.1, 1], [2.9, 6, 2]])
    assert [(l["n"], l["speaker"], l["start"], l["end"]) for l in lines] == [(1, 1, 0, 3.0), (2, 2, 3.0, 6.0)]
    assert [l["text"] for l in lines] == ["w0 w1 w2 w3 w4 w5", "w6 w7 w8 w9 w10 w11"]


def test_a_short_fragment_joins_its_speakers_neighbour():
    # "Yes." has no word times: the whole segment is one word, and joins with a space
    yes = {"start": 2.3, "end": 2.9, "text": "Yes.", "words": []}
    lines = dub.lines_from([segment(0, [" Are", " you", " coming", " today?"]), yes], [[0, 3, 1]])
    assert [(l["start"], l["end"], l["text"]) for l in lines] == [(0, 2.9, "Are you coming today? Yes.")]


def test_a_short_fragment_after_a_long_pause_stays_alone():
    lines = dub.lines_from([segment(0, [" Are", " you", " coming", " today?"]), segment(2.8, [" Yes."], step=0.6)],
                           [[0, 4, 1]])
    assert [(l["start"], l["end"], l["text"]) for l in lines] == [(0, 2.0, "Are you coming today?"),
                                                                 (2.8, 3.4, "Yes.")]


def test_a_long_segment_splits_at_the_sentence_end_nearest_its_middle():
    texts = [" a"] * 40
    texts[11], texts[21] = " end.", " “end.”"  # words ending at 6 s and 11 s; the middle is 10 s
    lines = dub.lines_from([segment(0, texts)], [[0, 20, 1]])
    assert spans(lines) == [(0, 11.0), (11.0, 20.0)]
    assert all(l["end"] - l["start"] <= dub.MAX_LINE_S for l in lines)


def test_with_no_sentence_end_the_split_takes_the_largest_gap():
    lines = dub.lines_from([segment(0, [" a"] * 30, gaps={14: 0.4})], [[0, 16, 1]])  # 15.4 s, a 0.4 s pause at 7 s
    assert spans(lines) == [(0, 7.0), (7.4, 15.4)]
    # words with no pause between them at all: the cut nearest the middle, never after the first word
    assert spans(dub.lines_from([segment(0, [" a"] * 26)], [[0, 13, 1]])) == [(0, 6.5), (6.5, 13.0)]


def test_a_single_word_is_never_split():
    lines = dub.lines_from([{"start": 0, "end": 14.0, "text": "Long.", "words": []}], [[0, 14, 1]])
    assert spans(lines) == [(0, 14.0)]


def test_a_word_in_no_turn_goes_to_the_nearest_turn():
    # "hm" (4.0-4.6 s) is in no turn: speaker 2's turn is nearest, and the short piece joins speaker 2's next line
    segs = [segment(0, [" one", " two", " three", " four"]), segment(4.0, [" hm"], step=0.6),
            segment(5, [" five", " six", " seven", " eight"])]
    lines = dub.lines_from(segs, [[0, 2, 1], [5, 8, 2]])
    assert [(l["speaker"], l["start"], l["end"], l["text"]) for l in lines] == [
        (1, 0, 2.0, "one two three four"), (2, 4.0, 7.0, "hm five six seven eight")]


def test_a_first_word_stretched_back_over_the_pause_goes_to_the_speaker_who_says_it():
    # Whisper starts "Not" where "garage?" ends: 0.25 s of it lies in speaker 2's turn, 0.23 s in speaker 1's
    words = [{"start": 27.78, "end": 28.86, "word": " Not"}, {"start": 28.86, "end": 29.14, "word": " yet."}]
    segs = [segment(27.46, [" garage?"], step=0.32), {"start": 27.78, "end": 29.14, "text": "Not yet.", "words": words}]
    lines = dub.lines_from(segs, [[26.22, 28.03, 2], [28.63, 32.01, 1]])
    assert [(l["speaker"], l["start"], l["text"]) for l in lines] == [(2, 27.46, "garage?"), (1, 27.78, "Not yet.")]


def test_a_segment_without_word_times_goes_to_the_speaker_who_says_most_of_it():
    # one long "word": its last 0.25 s alone lies mostly in the next speaker's turn
    lines = dub.lines_from([{"start": 0.0, "end": 4.0, "text": "A long thought."}], [[0.0, 3.8, 1], [3.8, 6.0, 2]])
    assert [(l["speaker"], l["text"]) for l in lines] == [(1, "A long thought.")]


def test_no_turns_makes_everyone_speaker_1():
    segs = [segment(0, [" Hello", " there."]), segment(3, [" Bye", " now."])]
    turns, talk = dub._turns({"turns": [], "talk": {}}, segs)
    assert turns == [[0, 1.0, 1], [3, 4.0, 1]] and talk == {1: 2.0}
    assert [l["speaker"] for l in dub.lines_from(segs, turns)] == [1, 1]
    # JSON stored the talk keys as strings
    assert dub._turns({"turns": [[0, 5.0, 2]], "talk": {"2": 5.0}}, segs) == ([[0, 5.0, 2]], {2: 5.0})


def test_chinese_words_join_without_spaces():
    assert dub.lines_from([segment(0, ["你好", "，", "世界", "。"])], [[0, 2, 1]])[0]["text"] == "你好，世界。"


# --- timing -------------------------------------------------------------------------------------------------------

def test_place_fits_into_following_silence():
    p = dub._place([0, 5], [4.9, 1], 10)[0]
    assert (p["at"], p["rate"], p["fit"], p["over_s"], p["late_s"]) == (0, 1, "fit", 0, 0)


def test_place_speeds_up_within_the_cap():
    p = dub._place([0, 4], [4.5, 1], 10)[0]
    assert (p["at"], p["fit"]) == (0, "stretched") and p["rate"] == pytest.approx(4.5 / 3.95, abs=1e-6)


def test_place_starts_early_into_silence_before():
    p = dub._place([0, 5, 8], [1, 3.9, 1], 10)[1]
    assert (p["rate"], p["fit"]) == (1.25, "early") and p["at"] == pytest.approx(7.95 - 3.12, abs=1e-9)
    assert p["late_s"] == 0


def test_place_flags_an_overrun_and_pushes_the_next_line():
    a, b, c = dub._place([0, 2, 3], [5, 1, 1], 10)
    assert (a["at"], a["rate"], a["fit"]) == (0, 1.25, "over") and a["over_s"] == pytest.approx(2.05)
    assert (b["rate"], b["fit"], b["over_s"]) == (1.25, "late", 0)
    assert b["at"] == pytest.approx(4.05) and b["late_s"] == pytest.approx(2.05)
    assert (c["rate"], c["fit"]) == (1, "fit") and c["at"] == pytest.approx(4.9) and c["late_s"] == pytest.approx(1.9)


def test_an_overrun_under_50_ms_is_not_flagged():
    # the page read 18 ms as "Too long by 0.0 s" and counted it as a line to check
    a, b = dub._place([0, 5], [(5 - dub.GAP_S + 0.018) * dub.MAX_SPEEDUP, 1], 10)
    assert a["fit"] == "late" and a["over_s"] == pytest.approx(0.018) and b["late_s"] == pytest.approx(0.018)


def test_place_never_overlaps_and_never_exceeds_1_25():
    rng = np.random.default_rng(0)
    for _ in range(200):
        n = int(rng.integers(1, 9))
        starts, lengths = sorted(rng.uniform(0, 30, n).tolist()), rng.uniform(0.05, 6, n).tolist()
        placed = dub._place(starts, lengths, starts[-1] + rng.uniform(0, 5))
        for i, p in enumerate(placed):
            assert 1 <= p["rate"] <= dub.MAX_SPEEDUP + 1e-9 and p["at"] >= 0
            if i + 1 < n:
                assert placed[i + 1]["at"] >= p["at"] + lengths[i] / p["rate"] + dub.GAP_S - 1e-9


def test_the_last_line_is_never_cut():
    p = dub._place([0, 8], [1, 4], 10)[1]
    assert p["fit"] == "over" and p["at"] + 4 / p["rate"] > 10


# --- audio --------------------------------------------------------------------------------------------------------

def tone(f, seconds, amp, rate=R44):
    return (amp * np.sin(2 * np.pi * f * np.arange(int(seconds * rate)) / rate)).astype(np.float32)


def amplitude(x, f, a, b, rate=R44):
    """The amplitude of x's f Hz component between a and b seconds (a whole number of its periods)."""
    seg = x[int(a * rate):int(b * rate)]
    return 2 * abs(np.dot(seg, np.exp(-2j * np.pi * f * np.arange(len(seg)) / rate))) / len(seg)


def test_trim_keeps_20_ms_around_speech():
    y = np.zeros(2 * R24, np.float32)
    y[R24 // 2:3 * R24 // 2] = tone(220, 1, 0.3, R24)
    y += 1e-4  # -80 dBFS: quiet
    assert np.array_equal(dub._trim(y, R24), y[int(0.48 * R24):int(1.52 * R24)])
    assert len(dub._trim(np.full(R24, 1e-4, np.float32), R24)) == 0


def test_stretch_by_1_25_shortens_and_keeps_pitch():
    out = dub._stretch(tone(220, 2, 0.3, R24), R24, 1.25, lambda: False)
    assert len(out) == int(1.6 * R24) and out.dtype == np.float32
    assert np.sqrt(np.mean(out[-R24 // 10:] ** 2)) > 0.1  # ffmpeg made it all, not the padding
    mid = out[R24 // 4:-R24 // 4]
    assert abs(np.argmax(np.abs(np.fft.rfft(mid))) * R24 / len(mid) - 220) / 220 < 0.02


def test_duck_is_minus_4_db_inside_with_150_ms_ramps():
    low = 10 ** (-4 / 20)
    g = dub._duck(4000, [(1000, 2000)], 1000)
    assert g.dtype == np.float32 and np.allclose(g[1000:2000], low)
    assert np.all(g[:850] == 1) and np.all(g[2150:] == 1)
    assert g[925] == pytest.approx((1 + low) / 2, abs=0.01) and g[2075] == pytest.approx((1 + low) / 2, abs=0.01)
    assert np.all(np.diff(g[850:1000]) < 0) and np.all(np.diff(g[2000:2150]) > 0)
    g = dub._duck(500, [(50, 100), (120, 500)], 1000)  # ramps cut at the ends; overlapping ramps keep the lower gain
    assert g[0] < 1 and np.allclose(g[120:], low) and g[110] < g[0]


def test_loudness_reads_ffmpegs_ebur128(tmp_path, monkeypatch):
    x = (0.1 * np.random.default_rng(0).standard_normal((10 * R44, 2)) * [1, 0.5]).astype(np.float32)
    sf.write(str(tmp_path / "noise.wav"), x, R44, subtype="FLOAT")
    assert dub._loudness(tmp_path / "noise.wav") == pytest.approx(analyze._lufs(x, R44), abs=0.5)
    sf.write(str(tmp_path / "silence.wav"), np.zeros((R44, 2), np.float32), R44, subtype="FLOAT")
    assert dub._loudness(tmp_path / "silence.wav") == -99.0
    monkeypatch.setenv("VS_FFMPEG", "/nonexistent/ffmpeg")
    with pytest.raises(RpcError) as e:
        dub._loudness(tmp_path / "noise.wav")
    assert e.value.code == "ffmpeg_missing"


@pytest.mark.parametrize("loud", [False, True])
def test_mix_keeps_the_background_lowers_it_under_voices_and_streams(tmp_path, monkeypatch, loud):
    """input.wav: a 200 Hz background (louder on the left) plus a 3 kHz "voice"; vocals.wav: that voice; the new voices:
    a 1 kHz tone in two spans, running 0.5 s past the input. Loud: the level the input asks for would clip."""
    bg = 4.25 if loud else 1.0
    voice = tone(3000, 6, 0.1)
    x = np.stack([tone(200, 6, 0.2 * bg) + voice, tone(200, 6, 0.12 * bg) + voice], 1)
    sf.write(str(tmp_path / "input.wav"), x, R44, subtype="FLOAT")
    sf.write(str(tmp_path / "vocals.wav"), np.stack([voice, voice], 1), R44, subtype="FLOAT")
    sf.write(str(tmp_path / "stem.wav"), voice, R44, subtype="FLOAT")
    voices, cuts = np.zeros(int(6.5 * R44), np.float32), [(R44, 2 * R44), (int(3.5 * R44), int(4.5 * R44))]
    for a, b in cuts:
        voices[a:b] = tone(1000, 1, 0.1)
    monkeypatch.setattr(dub, "BLOCK_S", 1)

    with pytest.raises(RpcError) as e:
        dub._mix(tmp_path, voices, cuts, lambda: True)
    assert e.value.code == "cancelled" and not (tmp_path / "dub.wav").exists()
    dub._mix(tmp_path, voices, cuts, lambda: False)

    info = sf.info(str(tmp_path / "dub.wav"))
    assert (info.subtype, info.channels, info.frames) == ("PCM_16", 2, len(voices))
    y = sf.read(str(tmp_path / "dub.wav"), dtype="float32")[0]
    for c in (0, 1):
        inside, outside = amplitude(y[:, c], 200, 1.3, 1.7), amplitude(y[:, c], 200, 2.4, 2.8)
        assert 20 * np.log10(inside / outside) == pytest.approx(-4, abs=0.3)
        assert amplitude(y[:, c], 3000, 0.5, 5.5) < 1e-3 * outside  # the original voice is gone
    assert amplitude(y[:, 0], 200, 2.4, 2.8) / amplitude(y[:, 1], 200, 2.4, 2.8) == pytest.approx(0.2 / 0.12, rel=0.01)
    left, right = amplitude(y[:, 0], 1000, 1.3, 1.7), amplitude(y[:, 1], 1000, 1.3, 1.7)
    assert left > 0.05 and left == pytest.approx(right, rel=1e-3)
    peak = float(np.abs(y).max())
    assert peak <= 10 ** (-1 / 20) + 1 / 32768
    if loud:  # held at -1 dBFS, quieter than the input
        assert peak == pytest.approx(10 ** (-1 / 20), abs=1e-3)
        assert dub._loudness(tmp_path / "dub.wav") < dub._loudness(tmp_path / "input.wav")
    else:
        assert dub._loudness(tmp_path / "dub.wav") == pytest.approx(dub._loudness(tmp_path / "input.wav"), abs=0.5)
    assert not list(tmp_path.glob("*.part.*"))


def test_mark_makes_one_watermarker_on_first_use(monkeypatch):
    made, rates = [], []

    class Marker:
        def __init__(self):
            made.append(self)

        def apply_watermark(self, y, sample_rate):
            rates.append(sample_rate)
            return y.astype(np.float64) * 2

    monkeypatch.setitem(sys.modules, "perth", types.SimpleNamespace(PerthImplicitWatermarker=Marker))
    monkeypatch.setattr(dub, "_perth", None)
    y = np.ones(10, np.float32)
    out = dub._mark(y, R24)
    dub._mark(y, R24)
    assert len(made) == 1 and rates == [R24, R24] and out.dtype == np.float32 and np.array_equal(out, 2 * y)


# --- video --------------------------------------------------------------------------------------------------------

COVER = """Input #0, mp3, from 'song.mp3':
  Duration: 00:03:00.00, start: 0.025057, bitrate: 320 kb/s
  Stream #0:0: Audio: mp3 (mp3float), 44100 Hz, stereo, fltp, 320 kb/s
  Stream #0:1: Video: mjpeg (Baseline), yuvj420p(pc, bt470bg/unknown/unknown), 600x600 [SAR 1:1 DAR 1:1], 90k tbr, 90k tbn (attached pic)
"""
MOVIE = """Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'clip.mp4':
  Duration: 00:00:10.00, start: 0.000000, bitrate: 5128 kb/s
  Stream #0:0[0x1](und): Audio: aac (LC) (mp4a / 0x6134706D), 48000 Hz, stereo, fltp, 128 kb/s (default)
  Stream #0:1[0x2](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(progressive), 1920x1080, 5000 kb/s, 30 fps (default)
"""


def test_video_codec_ignores_cover_art():
    assert dub._video_codec(COVER) is None
    assert dub._video_codec(MOVIE) == "h264"
    assert dub._video_codec("") is None


def test_video_args_copy_or_reencode():
    assert dub._video_args("h264") == ["-c:v", "copy"]
    assert dub._video_args("hevc") == ["-c:v", "copy", "-tag:v", "hvc1"]
    for codec in ("av1", "mpeg4", "vp9", "prores"):
        assert dub._video_args(codec) == X264


def make_video(path, *codec):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=1",
                    *codec, str(path)], check=True)


def video_md5(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "md5", "-"],
                          capture_output=True, text=True, check=True).stdout


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name:format_tags=comment",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    f = json.loads(out)
    return {s["codec_type"]: s["codec_name"] for s in f["streams"]}, f["format"].get("tags", {}).get("comment")


def test_mux_copies_h264_reencodes_what_mp4_refuses_and_fails_cleanly(tmp_path):
    sf.write(str(tmp_path / "dub.wav"), np.stack([tone(440, 1, 0.3)] * 2, 1), R44, subtype="PCM_16")
    make_video(tmp_path / "in.mp4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p")
    (tmp_path / "in.mp4").rename(tmp_path / "source")
    report = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(tmp_path / "source")],
                            capture_output=True, text=True).stderr
    assert dub._video_codec(report) == "h264"  # ffmpeg's own report reads as the canned one does
    dub._mux(tmp_path, "h264", lambda: False)
    assert probe(tmp_path / "dub.mp4") == ({"video": "h264", "audio": "aac"}, narrate.LABEL)
    assert video_md5(tmp_path / "dub.mp4") == video_md5(tmp_path / "source")  # copied, not re-encoded

    make_video(tmp_path / "in.mkv", "-c:v", "huffyuv", "-pix_fmt", "yuv422p")  # MP4 can't hold a copy of it
    (tmp_path / "in.mkv").replace(tmp_path / "source")
    dub._mux(tmp_path, "h264", lambda: False)
    assert probe(tmp_path / "dub.mp4")[0] == {"video": "h264", "audio": "aac"}

    (tmp_path / "dub.mp4").unlink()
    (tmp_path / "dub.wav").replace(tmp_path / "source")  # no video at all
    sf.write(str(tmp_path / "dub.wav"), np.stack([tone(440, 1, 0.3)] * 2, 1), R44, subtype="PCM_16")
    with pytest.raises(RpcError) as e:
        dub._mux(tmp_path, "h264", lambda: False)
    assert e.value.code == "mux_failed" and not (tmp_path / "dub.mp4").exists()


# --- the job ------------------------------------------------------------------------------------------------------

WORDS = {"A": "a", "B": "bbbbbbbbb"}  # B's words are long: each of B's lines must be sped up to fit, none overruns
SPEAKER = {"A": 1, "B": 2}  # A talks most


def turn_segments():
    """Whisper's transcript of the conversation: one segment per turn, words of 0.5 s."""
    out = []
    for who, s, e in CONVERSATION:
        words = [{"start": round(s + j * 0.5, 3), "end": round(s + (j + 1) * 0.5, 3), "word": f" {WORDS[who]}{j}"}
                 for j in range(round((e - s) / 0.5))]
        words[-1]["word"] += "."
        out.append({"start": s, "end": e, "text": "".join(w["word"] for w in words).strip(), "words": words})
    return out


class Fakes:
    """The models, faked. Kim: the stereo window as it is; Nemotron: the conversation's turns; CAM++: pitch_embed;
    Whisper: turn_segments() in `language`; the translator: "ES:" + text; Chatterbox: a 200 Hz tone of 0.06 s a
    character; Perth (the fit's mark): recorded. calls[name] counts each one's use; on[name](i) runs before the
    i-th (from 1) of "window" (Kim), "translate" and "speak"."""

    def __init__(self):
        self.calls = {"kim": 0, "window": 0, "diarize": 0, "transcribe": 0, "session": 0, "translate": 0, "speak": 0}
        self.on, self.gates, self.language, self.segments = {}, [], "en", turn_segments()
        self.translated, self.spoken, self.marks = [], [], []
        self.translation = lambda text, target: "ES:" + text

    def use(self, name):
        self.calls[name] += 1
        self.on.get(name, lambda i: None)(self.calls[name])

    def hold(self, name, at):
        """Holds the at-th use of `name` until the returned `go` is set; `inside` is set once it is held."""
        inside, go = threading.Event(), threading.Event()

        def on(i):
            if i == at:
                inside.set()
                assert go.wait(10)
        self.on[name] = on
        self.gates.append(go)
        return inside, go

    def stop(self, name, at):
        """The at-th use of `name` stops the job: kill() then makes it look like the engine died there."""
        def on(i):
            if i == at:
                raise RpcError("cancelled", "The engine stopped.")
        self.on[name] = on

    def kim(self):
        self.calls["kim"] += 1

        def fn(piece):
            assert piece.ndim == 2  # Kim hears the stereo pair
            self.use("window")
            return piece
        return fn

    def diarize(self, x16):
        self.calls["diarize"] += 1
        return [(s, e, RAW[w]) for w, s, e in CONVERSATION]

    def transcribe(self, audio, language="auto", progress=None, cancelled=None, words=False):
        assert words
        self.calls["transcribe"] += 1
        progress(1.0, "Transcribing")
        return {"language": self.language if language == "auto" else language, "segments": self.segments,
                "duration_s": len(audio) / 16000, "text": ""}

    @contextlib.contextmanager
    def session(self):
        self.calls["session"] += 1

        def tr(text, target):
            self.use("translate")
            self.translated.append((text, target))
            return self.translation(text, target)
        yield tr

    def synthesize(self, text, language, reference_wav, expressiveness=0.5, cancelled=None, waiting=None,
                   me="narration"):
        self.use("speak")
        self.spoken.append((text, language, reference_wav, me))
        return tone(200, 0.06 * len(text), 0.3, R24)

    def mark(self, y, rate):
        self.marks.append((len(y), rate))
        return y


def make_dirs(root, monkeypatch):
    d = types.SimpleNamespace(**{k: root / k for k in ("renders", "voices", "trash", "models")})
    for k in ("renders", "voices", "trash", "models"):
        monkeypatch.setenv(f"VS_{k.upper()}_DIR", str(getattr(d, k)))
    for m in {*analyze.MODELS, models.TRANSLATOR, tts.MLX, tts.TOKENIZER, tts.TORCH}:
        (d.models / m).mkdir(parents=True)
        (d.models / m / ".complete").touch()
    d.voices.mkdir()
    d.renders.mkdir()
    return d


def make_fakes(monkeypatch):
    f = Fakes()
    monkeypatch.setattr(analyze, "_kim", f.kim)
    monkeypatch.setattr(analyze, "_diarize", f.diarize)
    monkeypatch.setattr(analyze, "_embedder", lambda: pitch_embed)
    monkeypatch.setattr(analyze, "_whisper_unit", lambda x16: {"language": "en", "text": "Hello there.",
                                                               "avg_logprob": -0.3, "compression": 1.2})
    monkeypatch.setattr(analyze, "_free_whisper", lambda: None)
    monkeypatch.setattr(stt, "transcribe", f.transcribe)
    monkeypatch.setattr(dub, "_session", f.session)
    monkeypatch.setattr(tts, "synthesize", f.synthesize)
    monkeypatch.setattr(dub, "_mark", f.mark)
    return f


def stop_all(f):
    for go in f.gates:
        go.set()
    for jid in list(dub._jobs._live):  # no job outlives its test
        dub._jobs._live[jid].set()
    assert wait_for(lambda: not dub._jobs._live, 10)


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    return make_dirs(tmp_path, monkeypatch)


@pytest.fixture
def fakes(dirs, monkeypatch):
    f = make_fakes(monkeypatch)
    yield f
    stop_all(f)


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


def error(method, **params):
    r = call(method, **params)
    assert "error" in r, r
    return r["error"]["code"]


def start(dirs, src=None, name="conversation.wav", target="es", spoken=None, review=False):
    folder = dub.new_folder()
    shutil.copy(src or conversation(dirs.renders / "src.wav"), folder / "upload")
    return folder, dub.start(folder, name, target, spoken, review)


def finished(jid, seconds=60):
    assert wait_for(lambda: result("dub.get", id=jid)["status"] not in ("queued", "running"), seconds)
    return result("dub.get", id=jid)


def kill(folder):
    """What a killed engine leaves: no thread, and job.json still running."""
    assert wait_for(lambda: folder.name not in dub._jobs._live, 10)
    dub._jobs.update(folder, status="running")


def said(fakes):
    return [text for text, *_ in fakes.spoken]


def test_an_audio_dub_runs_every_stage_and_returns_stereo_audio_of_the_source_length(dirs, fakes):
    folder, jid = start(dirs)
    d = finished(jid)
    assert (d["status"], d["stage"], d["progress"], d["video"], d["language"], d["stale"]) == (
        "done", "mix", 1.0, None, "en", False)
    assert [(s["id"], s["name"], s["lines"], s["voice"]) for s in d["speakers"]] == [(1, "Speaker 1", 4, "own"),
                                                                                    (2, "Speaker 2", 3, "own")]
    path, media = dub.result_path(jid)
    info = sf.info(str(path))
    assert (media, info.channels, info.subtype) == ("audio/wav", 2, "PCM_16")
    assert abs(info.frames - int(LENGTH * R44)) <= 1
    lines = result("dub.lines", id=jid)
    assert [l["speaker"] for l in lines] == [SPEAKER[w] for w, _, _ in CONVERSATION]
    assert fakes.spoken == [("ES:" + l["text"], "es", folder / f"ref-{l['speaker']}.wav", "dub") for l in lines]
    assert all(l["spoken"] and l["skipped"] is None and l["flag"] is None for l in lines)
    sped = [l for l in lines if l["rate"] > 1]
    assert sped and {l["fit"] for l in sped} <= {"stretched", "early", "over", "late"}
    # every take is marked again before the mix: marked once, a take under the background loses the mark
    assert len(fakes.marks) == len(lines) and all(rate == R24 for _, rate in fakes.marks)
    assert {l["fit"] for l in lines if l["rate"] == 1} == {"fit"}
    assert not (folder / "source").exists() and not list(folder.glob("*.part.*"))
    assert fakes.calls["kim"] == fakes.calls["diarize"] == fakes.calls["transcribe"] == fakes.calls["session"] == 1


def frames(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                          "stream=nb_read_frames", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return int(out.stdout.strip())


def test_a_video_dub_copies_the_video_and_carries_the_ai_label(dirs, fakes):
    src = dirs.renders / "talk.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=64x48:rate=10:duration={LENGTH}",
                    "-i", str(conversation(dirs.renders / "src.wav")), "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)], check=True)
    folder, jid = start(dirs, src, "Our talk.mp4")
    d = finished(jid)
    assert (d["status"], d["video"]) == ("done", "h264")
    path, media = dub.result_path(jid)
    assert (path, media) == (folder / "dub.mp4", "video/mp4")
    assert probe(path) == ({"video": "h264", "audio": "aac"}, narrate.LABEL)
    assert frames(path) == frames(src) and video_md5(path) == video_md5(src)
    assert (folder / "source").exists()  # a video job keeps its file: the mix stage needs its picture


def test_review_pauses_after_translation_and_speak_continues_with_the_edits(dirs, fakes):
    folder, jid = start(dirs, review=True)
    d = finished(jid)
    assert (d["status"], d["stage"], d["reviewed"], d.get("error")) == ("review", "review", False, None)
    assert fakes.spoken == [] and not (folder / "dub.wav").exists()
    lines = result("dub.lines", id=jid)
    assert [l["translation"] for l in lines] == ["ES:" + l["text"] for l in lines]
    assert (lines[0]["room_s"], lines[-1]["room_s"]) == (7.05, round(LENGTH - 32.6, 3))  # to the next line; the end
    assert lines[0]["est_s"] == round(len(lines[0]["translation"]) / dub.LETTERS_PER_S, 2)
    assert {(l["spoken"], l["fit"], l["flag"]) for l in lines} == {(False, None, None)}
    assert result("dub.edit", id=jid, lines=[{"n": 2, "translation": "  Hola, ¿qué tal?  "}]) == {"stale": False}
    assert result("dub.lines", id=jid)[1]["translation"] == "  Hola, ¿qué tal?  "
    assert result("dub.speak", id=jid) == {}
    d = finished(jid)
    assert (d["status"], d["reviewed"]) == ("done", True)
    assert said(fakes) == ["ES:" + l["text"] if l["n"] != 2 else "Hola, ¿qué tal?" for l in lines]


def test_review_off_runs_straight_through(dirs, fakes):
    seen = []
    fakes.on["speak"] = lambda i: seen.append(dub._jobs.find(jid)[1]["status"])
    folder, jid = start(dirs, review=False)
    d = finished(jid)
    assert (d["status"], d["review"], d["reviewed"]) == ("done", False, True)
    assert set(seen) == {"running"} and len(seen) == len(CONVERSATION)


def test_resume_after_a_restart_continues_from_the_first_unfinished_stage(dirs, fakes):
    fakes.stop("speak", 3)
    folder, jid = start(dirs)
    kill(folder)
    assert result("dub.get", id=jid)["error"]["code"] == "interrupted"
    first = said(fakes)[:2]
    restarts = []
    fakes.on["speak"] = lambda i: restarts.append(dub._jobs.find(jid)[1]["restarts"])
    assert dub.resume_interrupted() == [jid]
    d = finished(jid)
    assert d["status"] == "done" and d["restarts"] == 0 and set(restarts) == {1}
    lines = result("dub.lines", id=jid)
    assert first + said(fakes)[2:] == ["ES:" + l["text"] for l in lines]  # each line spoken once
    assert fakes.calls["kim"] == fakes.calls["diarize"] == fakes.calls["transcribe"] == fakes.calls["session"] == 1


def stage(name):
    return next(s for s in dub.STAGES if s.name == name)


def test_a_half_written_stem_is_never_used(dirs, fakes):
    folder = dub.new_folder()
    x = np.stack([tone(220, 3, 0.2), tone(330, 3, 0.1)], 1)
    sf.write(str(folder / "input.wav"), x, R44, subtype="FLOAT")
    (folder / "vocals.part.wav").write_bytes(b"half a file")
    sep = stage("separate")
    assert not sep.done(folder, {})
    sep.run(folder, {}, lambda f: None, lambda: False)
    assert fakes.calls["kim"] == 1 and not (folder / "vocals.part.wav").exists() and sep.done(folder, {})
    stem = sf.read(str(folder / "stem.wav"), dtype="float32")[0]
    assert stem.ndim == 1 and np.allclose(stem, x.mean(1), atol=1e-6)

    (folder / "stem.wav").unlink()
    sf.write(str(folder / "vocals.wav"), x * 0.5, R44, subtype="FLOAT")
    sep.run(folder, {}, lambda f: None, lambda: False)
    assert fakes.calls["kim"] == 1  # vocals.wav was whole: only the stem is made again
    assert np.allclose(sf.read(str(folder / "stem.wav"), dtype="float32")[0], x.mean(1) * 0.5, atol=1e-6)


def test_an_audio_job_cut_off_after_decoding_only_deletes_its_source(dirs, fakes, monkeypatch):
    monkeypatch.setattr(analyze, "_decode", lambda *a, **k: pytest.fail("decoded again"))
    folder = dub.new_folder()
    src = conversation(dirs.renders / "src.wav")
    shutil.copy(src, folder / "source")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-ac", "2", "-c:a", "pcm_f32le",
                    str(folder / "input.wav")], check=True)
    dub._jobs.write(folder, {"id": folder.name, "created_at": jobs.now(), "file_name": "a.wav", "status": "running",
                             "stage": "decode", "progress": 0.0, "waiting": None, "duration_s": LENGTH,
                             "video": None, "spoken": None, "language": None, "target": "es", "review": True,
                             "reviewed": False, "speakers": None, "overruns": [], "warnings": [], "restarts": 0,
                             "consent": OLD_CONSENT})
    inside, go = fakes.hold("window", 1)
    assert dub.resume_interrupted() == [folder.name]
    assert inside.wait(10)  # separating
    assert not (folder / "source").exists() and (folder / "input.wav").exists()
    assert result("dub.get", id=folder.name)["stage"] == "separate"
    go.set()
    assert finished(folder.name)["status"] == "review"


def test_translation_resumes_from_the_first_untranslated_line(dirs, fakes):
    fakes.stop("translate", 3)
    folder, jid = start(dirs, review=True)
    kill(folder)
    lines = json.loads((folder / "lines.json").read_text())
    assert [l.get("translation") for l in lines[:3]] == ["ES:" + lines[0]["text"], "ES:" + lines[1]["text"], None]
    fakes.on.pop("translate")
    dub.resume_interrupted()
    assert finished(jid)["status"] == "review"
    assert [t for t, *_ in fakes.translated] == [l["text"] for l in lines]  # each line translated once
    assert fakes.calls["session"] == 2 and fakes.calls["transcribe"] == 1


def two_speakers(*a):
    """analyze._score's cards for the conversation: speaker 1 with 13.5 s of clean units, speaker 2 with 3 s."""
    return [card(1, [(0.5, 7.0), (11.7, 18.7)], True), card(2, [(7.6, 10.6)])]


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """Dubs made once and copied by each test that starts from one (a run takes a second or two): "done" (review
    off), and "reviewing" (at review, speaker 2 with no reference)."""
    out = {}
    with pytest.MonkeyPatch.context() as m:
        d = make_dirs(tmp_path_factory.mktemp("made"), m)
        f = make_fakes(m)
        try:
            for name, review in (("done", False), ("reviewing", True)):
                if review:
                    m.setattr(analyze, "_score", two_speakers)
                folder, jid = start(d, review=review)
                assert finished(jid)["status"] == name.replace("reviewing", "review")
                out[name] = folder
        finally:
            stop_all(f)
    return out


def copy_of(folder):
    copy = dub.new_folder()
    shutil.copytree(folder, copy, dirs_exist_ok=True)
    dub._jobs.update(copy, id=copy.name)
    return copy, copy.name


@pytest.fixture
def done(made, dirs, fakes):
    return copy_of(made["done"])


def test_editing_after_done_respeaks_only_changed_lines_and_remixes(done, fakes):
    folder, jid = done
    long = "Otra cosa más. " * 14  # 210 letters: 12.6 s of speech for 2.5 and 5 s of time
    assert result("dub.edit", id=jid, lines=[{"n": 6, "translation": long}, {"n": 7, "translation": long}]) == {
        "stale": True}
    assert result("dub.get", id=jid)["stale"]
    lines = result("dub.lines", id=jid)
    assert [(l["spoken"], l["flag"]) for l in lines[5:]] == [(False, "long"), (False, "long")]
    result("dub.speak", id=jid)
    d = finished(jid)
    assert (d["status"], d["stale"], d["overruns"]) == ("done", False, [6, 7])
    assert said(fakes) == [long.strip()] * 2 and fakes.translated == []
    lines = result("dub.lines", id=jid)
    assert [(l["fit"], l["flag"]) for l in lines[5:]] == [("over", "over"), ("over", "over")]
    assert lines[5]["over_s"] > 0 and lines[6]["late_s"] > 0  # pushed late by the line before, and too long itself
    assert sf.info(str(folder / "dub.wav")).frames > int(LENGTH * R44)  # never cut: the last line runs past the end

    fakes.spoken.clear()
    over = lines[5]["over_s"]
    result("dub.edit", id=jid, lines=[{"n": 7, "translation": ""}])
    result("dub.speak", id=jid)
    assert finished(jid)["overruns"] == [6] and said(fakes) == []
    lines = result("dub.lines", id=jid)
    assert not (folder / "line-7.wav").exists() and (lines[6]["fit"], lines[6]["skipped"]) == (None, "empty")
    assert 0 < lines[5]["over_s"] < over  # line 7's time went to line 6, which still runs past the end


def test_changing_a_speakers_voice_respeaks_their_lines_only(done, fakes):
    folder, jid = done
    assert result("dub.edit", id=jid, speakers=[{"id": 2, "voice": "default", "name": "  Ana  "}]) == {"stale": True}
    result("dub.speak", id=jid)
    d = finished(jid)
    assert d["status"] == "done" and [(s["name"], s["voice"]) for s in d["speakers"]] == [
        ("Speaker 1", "own"), ("Ana", "default")]
    lines = result("dub.lines", id=jid)
    assert [(t, r) for t, _, r, _ in fakes.spoken] == [("ES:" + l["text"], None) for l in lines if l["speaker"] == 2]
    result("dub.edit", id=jid, speakers=[{"id": 2, "name": ""}, {"id": 1, "voice": "speaker:2"}])
    assert [s["name"] for s in result("dub.get", id=jid)["speakers"]] == ["Speaker 1", "Speaker 2"]


def test_retarget_keeps_the_transcript_and_voices_and_translates_again(done, fakes):
    folder, jid = done
    fakes.translation = lambda text, target: f"{target.upper()}:{text}"
    assert result("dub.retarget", id=jid, target="fr") == {}
    d = finished(jid)
    assert (d["status"], d["target"]) == ("done", "fr")
    lines = result("dub.lines", id=jid)
    assert [l["translation"] for l in lines] == ["FR:" + l["text"] for l in lines]
    assert said(fakes) == ["FR:" + l["text"] for l in lines] and {lang for _, lang, _, _ in fakes.spoken} == {"fr"}
    assert fakes.calls["kim"] == fakes.calls["diarize"] == fakes.calls["transcribe"] == 0  # kept, not made again
    assert error("dub.retarget", id=jid, target="en") == "same_language"
    assert error("dub.retarget", id=jid, target="xx") == "bad_language"


def test_hearing_the_target_language_is_same_language_and_retarget_continues(dirs, fakes):
    fakes.language = "es"
    folder, jid = start(dirs)
    d = finished(jid)
    assert (d["status"], d["error"]["code"], d["language"], d["speakers"]) == ("error", "same_language", "es", None)
    assert (folder / "lines.json").exists() and fakes.calls["session"] == 0
    assert {(l["translation"], l["est_s"], l["flag"]) for l in result("dub.lines", id=jid)} == {(None, None, None)}
    for method, params in (("dub.edit", {"lines": [{"n": 1, "translation": "x"}]}),
                           ("dub.edit", {"speakers": [{"id": 1, "name": "Ana"}]}), ("dub.speak", {})):
        assert error(method, id=jid, **params) == "not_ready"  # nothing to edit or speak before translation
    assert error("dub.retarget", id=jid, target="es") == "same_language"
    result("dub.retarget", id=jid, target="fr")
    d = finished(jid)
    assert (d["status"], d["target"]) == ("done", "fr") and len(d["speakers"]) == 2
    assert fakes.calls["transcribe"] == 1


def card(k, units, enough=False):
    return {"id": k, "talk_s": 9.0, "language": "en", "quality": 80, "enough": enough, "snippets": [],
            "units": [{"start": a, "end": b, "score": 0.8, "passed": True, "bg_snr_db": 30.0, "region": i}
                      for i, (a, b) in enumerate(units)]}


def short(units, only_short):
    """Units under 2 s, failed as short: with only_short, they passed every other check."""
    return [dict(u, passed=False, reason="short", **({"only_short": True} if only_short else {})) for u in units]


SENTENCES = [(7.6, 9.4), (11.0, 12.8), (19.3, 21.0)]  # 5.3 s, each under 2 s


@pytest.mark.parametrize("units, seconds, voice, failed", [([(7.6, 11.1), (19.3, 22.8)], 6.98, "own", None),
                                                            ([(7.6, 10.6)], None, "default", None),
                                                            (SENTENCES, 5.28, "own", "only short"),
                                                            (SENTENCES, None, "default", "short and more")])
def test_a_speaker_with_little_clean_speech_gets_a_short_sample_or_studio_default(dirs, fakes, monkeypatch, units,
                                                                                  seconds, voice, failed):
    two = card(2, units)
    if failed:  # short sentences count when nothing else failed them
        two["units"] = short(two["units"], only_short=failed == "only short")
    monkeypatch.setattr(analyze, "_score", lambda *a: [card(1, [(0.5, 7.0), (11.7, 18.7)], True), two])
    folder, jid = start(dirs, review=True)
    one, two = finished(jid)["speakers"]
    assert one["reference_s"] == pytest.approx(13.48, abs=0.1) and one["voice"] == "own"  # its two units
    assert two["voice"] == voice and (folder / "ref-2.wav").exists() == bool(seconds)
    assert two["reference_s"] == (pytest.approx(seconds, abs=0.1) if seconds else None)


@pytest.fixture
def reviewing(made, dirs, fakes):
    return copy_of(made["reviewing"])


@pytest.mark.parametrize("change, code", [({"id": 2, "voice": "own"}, "bad_params"),
                                          ({"id": 1, "voice": "speaker:2"}, "bad_params"),
                                          ({"id": 1, "voice": "speaker:9"}, "bad_params"),
                                          ({"id": 1, "voice": str(uuid.uuid4())}, "not_found"),
                                          ({"id": 1, "voice": "x"}, "bad_params"), ({"id": 1, "voice": None}, "bad_params"),
                                          ({"id": 9, "voice": "default"}, "bad_params"),
                                          ({"id": 1, "name": "x" * 41}, "bad_params")])
def test_voice_choices_are_checked(reviewing, change, code):
    folder, jid = reviewing
    before = result("dub.get", id=jid)["speakers"]
    assert error("dub.edit", id=jid, speakers=[{"id": 2, "voice": "speaker:1"}, change]) == code
    assert result("dub.get", id=jid)["speakers"] == before  # nothing of a refused edit is kept
    assert error("dub.edit", id=jid, lines=[{"n": 1, "translation": "x" * 1001}]) == "text_too_long"
    assert error("dub.edit", id=jid, lines=[{"n": 99, "translation": "x"}]) == "bad_params"


def library_voice(dirs):
    vid = str(uuid.uuid4())
    (dirs.voices / vid).mkdir()
    sf.write(str(dirs.voices / vid / "reference.wav"), tone(200, 10, 0.3, R24), R24, subtype="PCM_16")
    (dirs.voices / vid / "voice.json").write_text(json.dumps({"id": vid, "name": "Mom", "created_at": jobs.now()}))
    return vid


def test_a_library_voice_deleted_before_speaking_ends_not_found_and_speak_can_retry(reviewing, dirs, fakes):
    folder, jid = reviewing
    vid = library_voice(dirs)
    assert result("dub.edit", id=jid, speakers=[{"id": 2, "voice": vid}]) == {"stale": False}
    shutil.rmtree(dirs.voices / vid)
    result("dub.speak", id=jid)
    d = finished(jid)
    assert (d["status"], d["error"]["code"], d["stage"]) == ("error", "not_found", "speak")
    assert error("dub.edit", id=jid, speakers=[{"id": 2, "voice": vid}]) == "not_found"
    result("dub.edit", id=jid, speakers=[{"id": 2, "voice": "speaker:1"}])
    result("dub.speak", id=jid)
    assert finished(jid)["status"] == "done"
    lines = result("dub.lines", id=jid)
    assert {r for t, _, r, _ in fakes.spoken} == {folder / "ref-1.wav"} and all(l["spoken"] for l in lines)


def test_each_line_is_translated_alone_and_an_empty_or_runaway_translation_is_flagged(dirs, fakes):
    texts = [s["text"] for s in fakes.segments]
    fakes.translation = lambda text, target: "" if text == texts[1] else "x" * 500 if text == texts[2] else "ES:" + text
    folder, jid = start(dirs, review=True)
    finished(jid)
    lines = result("dub.lines", id=jid)
    assert [(l["translation"], l["failed"], l["flag"]) for l in lines[1:3]] == [("", True, "empty")] * 2
    assert fakes.translated == [(l["text"], "es") for l in lines]  # once each, with no neighbours to stray into
    result("dub.edit", id=jid, lines=[{"n": 4, "translation": "   "}])
    result("dub.speak", id=jid)
    assert finished(jid)["status"] == "done"
    lines = result("dub.lines", id=jid)
    assert [(l["n"], l["skipped"], l["spoken"], l["fit"]) for l in lines if l["n"] in (2, 3, 4)] == [
        (2, "empty", False, None), (3, "empty", False, None), (4, "empty", False, None)]
    assert not (folder / "line-2.wav").exists() and len(fakes.spoken) == len(lines) - 3


def test_an_unspeakable_line_is_skipped_with_a_warning(dirs, fakes, monkeypatch):
    sixth = "ES:" + fakes.segments[5]["text"]

    def synthesize(text, *a, **k):
        if text == sixth:
            raise RpcError("text_too_long", "A word in this text is longer than 300 characters.")
        return fakes.synthesize(text, *a, **k)
    monkeypatch.setattr(tts, "synthesize", synthesize)
    folder, jid = start(dirs)
    d = finished(jid)
    assert d["status"] == "done" and d["warnings"] == ["Line 6 couldn’t be spoken and was left out."]
    assert result("dub.lines", id=jid)[5]["skipped"] == "unspeakable" and not (folder / "line-6.wav").exists()


def test_a_file_with_no_speech_is_refused(dirs, fakes):
    fakes.segments = []
    folder, jid = start(dirs)
    d = finished(jid)
    assert (d["status"], d["error"]["code"], d["stage"]) == ("error", "no_speech", "transcribe")
    assert error("dub.lines", id=jid) == "not_ready" and error("dub.resume", id=jid) == "cannot_resume"


def test_too_long_and_unreadable_files_end_the_job(dirs, fakes, monkeypatch):
    monkeypatch.setattr(dub, "MAX_S", 30)
    folder, jid = start(dirs)
    assert finished(jid)["error"]["code"] == "too_long"
    text = dirs.renders / "notes.txt"
    text.write_text("not audio\n" * 100)
    folder, jid = start(dirs, text)
    assert finished(jid)["error"]["code"] == "unreadable_audio"
    assert fakes.calls["kim"] == 0


def test_cancel_stops_within_one_line_and_resume_continues(dirs, fakes):
    inside, go = fakes.hold("speak", 2)
    folder, jid = start(dirs)
    assert inside.wait(30)
    result("dub.cancel", id=jid)
    go.set()
    d = finished(jid)
    assert (d["status"], d["stage"]) == ("cancelled", "speak") and fakes.calls["speak"] == 2
    result("dub.resume", id=jid)
    assert finished(jid)["status"] == "done"
    assert len(said(fakes)) == len(CONVERSATION) and fakes.calls["session"] == 1


def test_delete_while_running_trashes_it_once_stopped(dirs, fakes):
    inside, go = fakes.hold("window", 1)
    folder, jid = start(dirs)
    assert inside.wait(10)
    result("dub.delete", id=jid)
    assert folder.exists() and result("dub.list") == []
    go.set()
    assert wait_for(lambda: not folder.exists(), 10)
    assert [p.name for p in dirs.trash.iterdir()] == [f"dub-{jid}"]


def test_one_dub_at_a_time_the_next_waits_queued(dirs, fakes):
    inside, go = fakes.hold("window", 1)
    _, first = start(dirs, review=True)
    assert inside.wait(10)
    _, second = start(dirs, review=True)
    assert wait_for(lambda: result("dub.get", id=second)["waiting"] == "Waiting for another dub to finish", 5)
    assert result("dub.get", id=second)["status"] == "queued"
    assert [j["status"] for j in result("dub.list")] in (["queued", "running"], ["running", "queued"])
    go.set()
    assert finished(first)["status"] == finished(second)["status"] == "review"
    assert result("dub.get", id=second)["waiting"] is None


def test_model_stages_run_alone_and_name_themselves_dub(dirs, fakes, monkeypatch):
    monkeypatch.setattr(tts, "synthesize", REAL_SYNTHESIZE)
    monkeypatch.setattr(tts, "_backend", lambda kind: pytest.fail("Chatterbox loaded beside the translator"))
    inside, go = fakes.hold("translate", 1)
    folder, jid = start(dirs, review=True)
    assert inside.wait(30)
    seen, stop, codes = [], threading.Event(), []

    def narrate():
        try:
            tts.synthesize("Hello.", "en", None, cancelled=stop.is_set, waiting=seen.append)
        except RpcError as e:
            codes.append(e.code)
    t = threading.Thread(target=narrate)
    t.start()
    assert wait_for(lambda: seen == ["Waiting for Dub to finish"], 5), seen
    stop.set()
    t.join(5)
    assert codes == ["cancelled"]
    go.set()
    assert finished(jid)["status"] == "review"


REAL_SYNTHESIZE = tts.synthesize


def job_state(folder, **changes):
    state = {"id": folder.name, "created_at": jobs.now(), "file_name": "a.wav", "status": "error", "stage": "decode",
             "progress": 0.0, "waiting": None, "duration_s": None, "video": None, "spoken": None, "language": None,
             "target": "es", "review": True, "reviewed": False, "speakers": None, "overruns": [], "warnings": [],
             "restarts": 2, "consent": OLD_CONSENT}
    dub._jobs.write(folder, state | changes)


def test_resume_refuses_permanent_errors_and_missing_files(dirs, monkeypatch):
    for code in ("no_speech", "unreadable_audio", "too_long"):
        folder = dub.new_folder()
        (folder / "input.wav").write_bytes(b"x")
        job_state(folder, error={"code": code, "message": "x"})
        assert error("dub.resume", id=folder.name) == "cannot_resume"
    folder = dub.new_folder()
    job_state(folder, status="running")  # interrupted before decode finished, its file gone
    assert error("dub.resume", id=folder.name) == "cannot_resume"
    ran = []
    monkeypatch.setattr(dub, "_work", lambda folder, cancel: ran.append(dub._jobs.read(folder)))
    (folder / "source").write_bytes(b"x")
    assert result("dub.resume", id=folder.name) == {}
    assert wait_for(lambda: ran) and (ran[0]["status"], ran[0]["restarts"], "error" in ran[0]) == ("queued", 0, False)


@pytest.mark.parametrize("bad", ["../x", "nope", str(uuid.uuid4()), str(uuid.uuid4()).upper(), None, 3])
def test_unknown_or_malformed_dub_ids_are_not_found(dirs, bad):
    for method in ("dub.get", "dub.lines", "dub.edit", "dub.speak", "dub.retarget", "dub.resume", "dub.cancel",
                   "dub.delete"):
        assert error(method, id=bad) == "not_found"


# --- the HTTP routes and start-up --------------------------------------------------------------------------------

@pytest.fixture
def client(web, dirs):
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        yield c


def post_dub(client, src, query="target=es&review=1", name="conversation.wav"):
    with open(src, "rb") as f:
        return client.post(f"/api/dub?{query}", headers=SAME, files={"file": (name, f, "audio/wav")})


def test_a_dub_starts_with_no_consent_box_and_keeps_no_consent_record(client, dirs, fakes):
    r = post_dub(client, conversation(dirs.renders / "src.wav"))
    assert r.status_code == 201, r.text
    jid = r.json()["id"]
    assert finished(jid)["status"] == "review"
    assert "consent" not in json.loads((dirs.renders / "dubs" / jid / "job.json").read_text())
    assert dub.check("es", "", "1") == ("es", None, True)


def test_a_dub_started_before_keeps_its_consent_record_and_still_opens_and_exports(client, dirs, fakes):
    folder, jid = start(dirs)
    assert finished(jid)["status"] == "done"
    dub._jobs.update(folder, consent=OLD_CONSENT)  # job.json as a dub started before 2026-12-24 has it
    d = result("dub.get", id=jid)
    assert (d["status"], d["consent"]) == ("done", OLD_CONSENT)
    assert [j["id"] for j in result("dub.list")] == [jid] and result("dub.lines", id=jid)
    r = client.get(f"/api/dub/{jid}/export?format=wav")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"


@pytest.mark.parametrize("query, status, code", [
    ("target=xx", 400, "bad_language"), ("target=es&spoken=zz", 400, "bad_language"),
    ("target=es&spoken=es", 400, "same_language"), ("target=es&review=yes", 400, "bad_params"),
    ("target=es&missing", 409, "model_missing")])
def test_dub_upload_checks_the_query_before_reading_the_body(web, dirs, query, status, code):
    if query.endswith("&missing"):
        (dirs.models / models.TRANSLATOR / ".complete").unlink()
    read = []

    async def receive():
        read.append(1)
        return {"type": "http.disconnect"}
    sent = []

    async def send(message):
        sent.append(message)
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/api/dub", "raw_path": b"/api/dub", "query_string": query.encode(), "root_path": "",
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", PORT),
             "headers": [(b"host", f"127.0.0.1:{PORT}".encode()), (b"origin", BASE.encode()),
                         (b"content-type", b"multipart/form-data; boundary=b")]}
    asyncio.run(server.create_app(PORT)(scope, receive, send))
    body = json.loads(b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"))
    assert (sent[0]["status"], body["error"]["code"], read) == (status, code, [])
    if code == "model_missing":
        assert body["error"]["message"] == "Download Translator (Hy-MT3 1.8B) in Models first."
    assert not (dirs.renders / "dubs").exists() or list((dirs.renders / "dubs").iterdir()) == []


def test_a_dub_upload_the_page_cancels_raises_nothing_and_leaves_no_folder(web, dirs):
    # raised, the disconnect came back as a 500 and uvicorn logged its traceback; an answer to nobody is dropped
    status = asyncio.run(raw_post(server.create_app(PORT), "/api/dub", FILE_PART + b"x" * 5000,
                                  content_type="multipart/form-data; boundary=b", query=b"target=es"))
    assert status == 400 and list((dirs.renders / "dubs").iterdir()) == []


def test_dub_routes_validate_ids_and_ranges(client, dirs, fakes):
    r = post_dub(client, conversation(dirs.renders / "src.wav"), name="Our talk.wav")
    assert r.status_code == 201, r.text
    jid = r.json()["id"]
    assert finished(jid)["status"] == "review"
    base = f"/api/dub/{jid}"
    for path in ("/api/dub/nope/input.wav", f"/api/dub/{uuid.uuid4()}/result", "/api/dub/..%2F..%2Fetc/input.wav",
                 f"{base}/audio?start=0&end=31", f"{base}/audio?start=3&end=2", f"{base}/audio?start=nan&end=2",
                 f"{base}/audio?start=30&end=39", f"{base}/ref/x.wav", f"{base}/ref/9.wav", f"{base}/line/1.wav",
                 f"{base}/result"):
        assert client.get(path).status_code == 404, path
    assert client.get(f"{base}/export?format=wav").status_code == 409
    assert client.get(f"{base}/export?format=pdf").status_code == 400
    assert client.get(f"{base}/subtitles?format=txt").status_code == 400
    r = client.get(f"{base}/audio?start=1&end=3.5")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    info = sf.info(io.BytesIO(r.content))
    assert (info.frames, info.channels, info.subtype) == (int(2.5 * R44), 2, "PCM_16")
    assert client.get(f"{base}/input.wav").status_code == client.get(f"{base}/ref/1.wav").status_code == 200

    result("dub.speak", id=jid)
    assert finished(jid)["status"] == "done"
    assert client.get(f"{base}/line/1.wav").status_code == 200
    r = client.get(f"{base}/result")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert client.get(f"{base}/export?format=mp4").status_code == 400  # an audio job
    spool = dirs.renders / "spool"
    spool.mkdir()
    with pytest.MonkeyPatch.context() as m:
        m.setattr(dub.tempfile, "tempdir", str(spool))
        for fmt, media in (("wav", "audio/wav"), ("mp3", "audio/mpeg")):
            r = client.get(f"{base}/export?format={fmt}")
            assert r.status_code == 200 and r.headers["content-type"] == media
            assert probe_bytes(r.content, dirs.renders / f"out.{fmt}") == narrate.LABEL
            assert "filename*=UTF-8''Our%20talk%20%E2%80%93%20Spanish." + fmt in r.headers["content-disposition"]
            assert f'filename="Our talk - Spanish.{fmt}"' in r.headers["content-disposition"]
        assert wait_for(lambda: list(spool.iterdir()) == [], 5)  # each export's folder removed once sent
        r = client.get(f"{base}/export?format=wav", headers={"Range": "bytes=0-99"})
        assert r.status_code == 206 and len(r.content) == 100
    r = client.get(f"{base}/subtitles?format=srt")
    lines = result("dub.lines", id=jid)
    assert r.status_code == 200 and r.text.startswith("1\n00:00:00,500 --> 00:00:07,000\nES:" + lines[0]["text"])
    assert r.text.count("ES:") == len(lines) and 'filename="Our talk - Spanish.srt"' in r.headers["content-disposition"]
    assert client.get(f"{base}/subtitles?format=vtt").text.startswith("WEBVTT\n\n00:00:00.500 --> 00:00:07.000\n")


def probe_bytes(data, path):
    path.write_bytes(data)
    return probe(path)[1]


def test_server_start_resumes_interrupted_dubs_and_trashes_old_ones(dirs, monkeypatch):
    ran = []
    monkeypatch.setattr(dub, "_work", lambda folder, cancel: ran.append((folder.name, dub._jobs.read(folder))))
    stale, old, spent = dub.new_folder(), dub.new_folder(), dub.new_folder()
    job_state(stale, status="running", restarts=0)
    job_state(spent, status="running", restarts=dub.MAX_RESTARTS)  # it brought the engine down twice: it stays
    job_state(old, status="done")
    os.utime(old, (time.time() - 8 * 86400,) * 2)
    running, release = threading.Event(), threading.Event()
    runs = iter([lambda: running.set() or release.wait(10), lambda: None])
    monkeypatch.setattr(server.uvicorn, "Server", lambda config: types.SimpleNamespace(run=next(runs), started=True))
    monkeypatch.setenv("VS_NO_BROWSER", "1")
    monkeypatch.setenv("HF_HUB_OFFLINE", os.environ.get("HF_HUB_OFFLINE", "0"))
    first = threading.Thread(target=server.main)
    first.start()
    try:
        assert running.wait(10) and wait_for(lambda: ran, 5)
        assert [(jid, s["status"], s["restarts"]) for jid, s in ran] == [(stale.name, "queued", 1)]
        assert result("dub.get", id=spent.name)["error"]["code"] == "interrupted"
        assert [p.name for p in dirs.trash.iterdir()] == [f"dub-{old.name}"]
        dub._jobs.update(stale, status="running")  # as if the first engine were still dubbing it
        server.main()  # a second engine, not alone on the folders, resumes nothing
        time.sleep(0.3)
        assert len(ran) == 1
    finally:
        release.set()
        first.join(10)


def test_a_dub_the_start_resumes_never_reads_interrupted_and_a_quit_marks_it(dirs, monkeypatch):
    inside, release, seen = threading.Event(), threading.Event(), {}

    def work(folder, cancel):
        inside.set()
        release.wait(10)
    monkeypatch.setattr(dub, "_work", work)
    monkeypatch.setattr(dub._jobs, "resuming", False)  # whatever happens below, later tests start from this
    stale = dub.new_folder()
    job_state(stale, status="running", restarts=0)

    class Server:  # listens, is asked about the dub before the resume ran, then stops normally while it runs
        def __init__(self, config):
            self.started = False

        def run(self):
            seen["listening"] = result("dub.get", id=stale.name)["status"]
            self.started = True
            seen["resumed"] = inside.wait(10)
    monkeypatch.setattr(server.uvicorn, "Server", Server)
    monkeypatch.setenv("VS_NO_BROWSER", "1")
    monkeypatch.setenv("HF_HUB_OFFLINE", os.environ.get("HF_HUB_OFFLINE", "0"))
    try:
        server.main()
        assert seen == {"listening": "running", "resumed": True}
        assert dub._jobs._stored(stale)["quit"] is True  # the next start counts no crash for it
    finally:
        release.set()
        assert wait_for(lambda: not dub._jobs._live, 5)


# --- the real models (opt-in: VS_TEST_MODELS_DIR) ----------------------------------------------------------------

def real_dirs(tmp_path, monkeypatch):
    d = os.environ.get("VS_TEST_MODELS_DIR")
    need = {*analyze.MODELS, models.TRANSLATOR, *tts.required_models("es")}
    if not (d and all((Path(d) / m / ".complete").exists() for m in need) and shutil.which("say")):
        pytest.skip("set VS_TEST_MODELS_DIR to a models dir with the Analyze models, the translator and Chatterbox, "
                    "on macOS")
    monkeypatch.setenv("VS_MODELS_DIR", d)  # read only
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    for k in ("renders", "voices", "trash"):
        (tmp_path / k).mkdir()
        monkeypatch.setenv(f"VS_{k.upper()}_DIR", str(tmp_path / k))


def said_by_two(d):
    """About 40 s: two macOS voices taking turns (0.6 s apart) over pink noise at -35 dBFS."""
    from test_analyze import MAIN, OTHER
    pieces = [np.zeros(R44 // 2, np.float32)]
    # Two questions per turn: one short question each (7.5 s in all) leaves under REF_MIN_S of units that pass
    # CAM++, and with review off such a minor speaker rightly gets Studio Default
    for i, (voice, text) in enumerate([(MAIN[0], MAIN[1][0]), (OTHER[0], f"{OTHER[1][0]} {OTHER[1][2]}"),
                                       (MAIN[0], MAIN[1][1]), (OTHER[0], f"{OTHER[1][1]} {OTHER[1][3]}")]):
        subprocess.run(["say", "-v", voice, "-o", str(d / f"{i}.aiff"), text], check=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(d / f"{i}.aiff"), "-ac", "1", "-ar",
                        str(R44), str(d / f"{i}.wav")], check=True)
        x = sf.read(str(d / f"{i}.wav"), dtype="float32")[0]
        pieces += [0.25 * x / (np.abs(x).max() + 1e-9), np.zeros(int(0.6 * R44), np.float32)]
    voices = np.concatenate(pieces)
    white = np.fft.rfft(np.random.default_rng(0).standard_normal(len(voices)))
    pink = np.fft.irfft(white / np.sqrt(np.maximum(np.arange(len(white)), 1)), len(voices))
    pink *= 10 ** (-35 / 20) / np.sqrt(np.mean(pink ** 2))
    path = Path(d) / "talk.wav"
    sf.write(str(path), (voices + pink).astype(np.float32), R44, subtype="PCM_16")
    return path


@pytest.mark.model
def test_real_dub_of_a_two_person_talk_into_spanish(tmp_path, monkeypatch):
    real_dirs(tmp_path, monkeypatch)
    import perth
    src = said_by_two(tmp_path)
    folder, jid = start(types.SimpleNamespace(renders=tmp_path / "renders"), src, review=False)
    d = finished(jid, 3600)
    assert d["status"] == "done", d
    assert d["language"] == "en" and [s["voice"] for s in d["speakers"]] == ["own", "own"]
    assert abs(sf.info(str(folder / "dub.wav")).frames - sf.info(str(src)).frames) <= 1
    lines = result("dub.lines", id=jid)
    assert all(l["translation"] and l["spoken"] for l in lines)
    for l in lines:
        y = sf.read(str(folder / f"line-{l['n']}.wav"), dtype="float32")[0]
        assert np.mean(perth.PerthImplicitWatermarker().get_watermark(y, sample_rate=R24)) > 0.9
