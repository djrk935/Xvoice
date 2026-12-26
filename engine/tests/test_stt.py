import importlib, io, os, shutil, subprocess, threading, time, types, wave
from pathlib import Path
import numpy as np
import pytest

from voicestudio_engine import models, rpc, stt, transcript
from voicestudio_engine.rpc import RpcError

MODEL = "whisper-large-v3-turbo"
WAITING = (0, "Waiting for another transcription to finish")


def seconds(s, value=0.1):
    """`s` seconds of buzzy syllables (a 150 Hz square wave, 0.2 s on, 0.1 s off): speech-like to stt's detector,
    which wants sound that starts and stops across many frequencies. `value` is the level: 0.1 = -20 dBFS."""
    t = np.arange(int(16000 * s)) / 16000
    return (value * np.sign(np.sin(2 * np.pi * 150 * t)) * (t % 0.3 < 0.2)).astype(np.float32)


def wav_bytes(s, rate=16000, channels=1, width=2):
    """`s` seconds of seconds()'s syllables at half full scale as 16-bit mono 16 kHz WAV; other formats hold zeros."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes((seconds(s, 0.5) * 32768).astype("<i2").tobytes() if (rate, channels, width) == (16000, 1, 2)
                      else bytes(int(s * rate) * channels * width))
    return buf.getvalue()


def ffmpeg(out, *args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args, str(out)], check=True)
    return out


class FakeWhisper:
    """Stands in for mlx_whisper's transcribe(): drives that module's tqdm the way the real one does,
    one update per 30 s window (3000 frames). `gate`, if set, holds every window until it is set.
    It is also the loaded model, whose detect_language() answers `language`; `heard` notes, per call, whether
    the 30 s it was given held any sound. `segments`: (start, end, text) to answer with, the same for every call."""

    def __init__(self):
        self.calls, self.gate, self.inside, self.windows = [], None, threading.Event(), 0
        self.dims, self.language, self.heard = types.SimpleNamespace(n_mels=128), "en", []
        self.segments = [(0.0, 1.5000000000000002, " Hello there."), (1.5, 2.0, " ")]
        self.words = [(0.0, 0.6, " Hello"), (0.7, 1.5000000000000002, " there.")]  # with word_timestamps

    def detect_language(self, mel):
        self.heard.append(float(mel.max() - mel.min()) > 0)  # Whisper's mel of pure silence is one flat value
        return None, {"de": 0.05, self.language: 0.9}

    def __call__(self, audio, **kw):
        self.calls.append((audio, kw))
        frames = len(audio) // 160
        with importlib.import_module("mlx_whisper.transcribe").tqdm.tqdm(total=frames, unit="frames",
                                                                          disable=True) as bar:
            for seek in range(0, frames, 3000):
                self.windows += 1
                self.inside.set()
                if self.gate:
                    assert self.gate.wait(5)
                bar.update(min(3000, frames - seek))
        segments = [{"start": a, "end": b, "text": t, "tokens": [i]} for i, (a, b, t) in enumerate(self.segments)]
        for seg in segments if kw.get("word_timestamps") else []:  # as Whisper: a blank segment has none
            seg["words"] = [{"word": w, "start": a, "end": b, "probability": 0.9} for a, b, w in self.words
                            if seg["text"].strip()]
        return {"language": kw["language"] or "en", "text": "".join(s["text"] for s in segments), "segments": segments}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    d = tmp_path / "models" / MODEL
    d.mkdir(parents=True)
    (d / ".complete").touch()
    monkeypatch.setenv("VS_MODELS_DIR", str(d.parent))
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    return d


@pytest.fixture
def whisper(installed, monkeypatch):
    fake = FakeWhisper()
    mod = importlib.import_module("mlx_whisper.transcribe")
    monkeypatch.setattr(mod, "transcribe", fake)
    monkeypatch.setattr(mod.ModelHolder, "get_model", lambda path, dtype: fake)
    yield fake
    if fake.gate:
        fake.gate.set()  # never leave a test thread blocked


def code(excinfo):
    return excinfo.value.code


def run_in_thread(fn):
    box = {}

    def target():
        try:
            box["result"] = fn()
        except Exception as e:
            box["error"] = e
    t = threading.Thread(target=target, daemon=True)
    t.start()
    return t, box


# --- checks before any work -----------------------------------------------------

@pytest.mark.parametrize("language", ["xx", "EN", "english", "", None])
def test_bad_language(whisper, language):
    with pytest.raises(RpcError) as e:
        stt.transcribe(seconds(1), language)
    assert code(e) == "bad_language"
    assert whisper.calls == []


def test_model_missing_when_not_marked_complete(whisper, installed):
    (installed / ".complete").unlink()
    with pytest.raises(RpcError) as e:
        stt.transcribe(seconds(1))
    assert code(e) == "model_missing"
    assert str(e.value) == "Download Whisper Large v3 Turbo in Models first."
    assert whisper.calls == []


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    (d / "text.mp3").write_text("this is a text file, not audio\n" * 200)
    video = ["-f", "lavfi", "-i", "testsrc=duration=2:size=64x64:rate=10"]
    syllables = ["-f", "lavfi", "-i", "aevalsrc=0.125*sgn(sin(2*PI*150*t))*lt(mod(t\\,0.3)\\,0.2):s=44100:d=2"]
    return {"text": d / "text.mp3",
            "no_audio": ffmpeg(d / "silent.mp4", *video, "-c:v", "mpeg4"),
            "stereo_44k": ffmpeg(d / "syllables.wav", *syllables, "-ac", "2"),
            "video": ffmpeg(d / "v.mp4", *video, *syllables, "-c:v", "mpeg4", "-shortest")}


@pytest.mark.parametrize("kind", ["text", "no_audio"])
def test_unreadable_audio(whisper, media, kind):
    with pytest.raises(RpcError) as e:
        stt.transcribe(media[kind])
    assert code(e) == "unreadable_audio"
    assert whisper.calls == []


def test_ffmpeg_missing(whisper, media, monkeypatch):
    monkeypatch.setenv("VS_FFMPEG", "/nonexistent/ffmpeg")
    with pytest.raises(RpcError) as e:
        stt.transcribe(media["stereo_44k"])
    assert code(e) == "ffmpeg_missing"


# --- decoding and the result ------------------------------------------------------

@pytest.mark.parametrize("kind", ["stereo_44k", "video"])
def test_file_is_decoded_to_16k_mono_float32(whisper, media, kind):
    r = stt.transcribe(media[kind])
    (audio, kw), = whisper.calls
    assert audio.dtype == np.float32 and audio.ndim == 1
    assert abs(len(audio) - 32000) < 400  # 2 s at 16 kHz, give or take codec padding
    rms = lambda a: np.sqrt(np.mean(np.square(a)))
    assert rms(audio) == pytest.approx(rms(seconds(2, 0.125)), rel=0.05)  # the same syllables, 1/8 of full scale
    assert r["duration_s"] == pytest.approx(2.0, abs=0.03)


def test_result_shape_and_formats(whisper):
    r = stt.transcribe(seconds(2), "fr")
    segs = [{"start": 0.0, "end": 1.5, "text": "Hello there."}]
    assert r == {"language": "fr", "duration_s": 2.0, "segments": segs, "text": "Hello there.",
                 "txt": transcript.to_txt(segs), "srt": transcript.to_srt(segs), "vtt": transcript.to_vtt(segs)}


def test_decode_options(whisper, installed):
    stt.transcribe(seconds(1))
    _, kw = whisper.calls[0]
    assert kw["path_or_hf_repo"] == str(installed)
    assert kw["language"] == "en" and whisper.heard == [True]  # auto: detected first, then passed on
    assert kw["condition_on_previous_text"] is False


def test_clip_under_0_3_s_is_empty_without_the_model(whisper):
    r = stt.transcribe(seconds(0.29), "auto")
    assert (r["text"], r["segments"], r["txt"]) == ("", [], "")
    assert whisper.calls == []


def test_silence_is_empty_without_the_model(whisper):
    # Whisper turbo writes "Thank you." over silence and its no-speech score is always 0, so loudness decides
    r = stt.transcribe(seconds(5, 0.005), "en")  # -46 dBFS throughout
    assert (r["language"], r["text"], r["segments"], r["duration_s"]) == ("en", "", [], 5.0)
    assert whisper.calls == []


def tone(s, *freqs, level=0.1):
    t = np.arange(int(16000 * s)) / 16000
    return (level * sum(np.sin(2 * np.pi * f * t) for f in freqs)).astype(np.float32)


def noise(s, dbfs, seed=0):
    return (np.random.default_rng(seed).standard_normal(int(16000 * s)) * 10 ** (dbfs / 20)).astype(np.float32)


def with_click(audio):
    t = np.arange(160) / 16000
    audio[32000:32160] += 0.14 * np.sin(2 * np.pi * 1000 * t)  # 10 ms at -20 dBFS: a tick or a mouse click
    return audio


@pytest.fixture(scope="module")
def sounds(tmp_path_factory):
    """Sound without speech. Whisper turbo writes "Thank you." (or "." or worse) over each of these."""
    d = tmp_path_factory.mktemp("sounds")
    t = np.arange(20 * 16000) / 16000
    return {"fan at -40 dBFS": ffmpeg(d / "fan.wav", "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.03:d=3:seed=1"),
            "loud pink noise": ffmpeg(d / "pink.wav", "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.3:d=8:seed=2"),
            "steady tone": tone(8, 440),
            "melody": (0.3 * np.sin(2 * np.pi * (330 + 110 * (np.floor(t * 4) % 5)) * t)
                       * (t % 0.25 < 0.2)).astype(np.float32),  # notes with gaps between
            "chord with tremolo": tone(10, 262, 330, 392) * (0.6 + 0.4 * np.sin(np.pi * 4 * t[:160000])).astype(np.float32),
            "0.2 s noise burst": np.concatenate([np.zeros(48000, np.float32), noise(0.2, -15), np.zeros(48000, np.float32)]),
            "click in quiet noise": with_click(noise(4, -71)),
            "click then silence": with_click(np.zeros(16000 * 3, np.float32))}


@pytest.mark.parametrize("kind", ["fan at -40 dBFS", "loud pink noise", "steady tone", "melody", "chord with tremolo",
                                  "0.2 s noise burst", "click in quiet noise", "click then silence"])
def test_sound_without_speech_is_empty_without_the_model(whisper, sounds, kind):
    r = stt.transcribe(sounds[kind], "en")
    assert (r["text"], r["segments"], r["srt"]) == ("", [], "")
    assert whisper.calls == []


def test_one_quick_syllable_runs_the_model(whisper):
    # 0.15 s: a quick "sí" or "no" is not much longer (macOS says "Sí." in 0.26 s); only speech gets this far
    whisper.segments = [(1.0, 1.2, " Sí.")]
    assert stt.transcribe(np.concatenate([np.zeros(16000, np.float32), seconds(0.15)]), "es")["text"] == "Sí."


def test_words_made_up_over_silence_or_after_the_end_are_dropped(whisper):
    # Whisper turbo answers a silent last window with "Thank you." running past the end of the file
    audio = np.concatenate([seconds(14), np.zeros(17 * 16000, np.float32)])  # 31 s
    whisper.segments = [(0.0, 13.9, " Hello there."), (13.9, 14.6, " ."), (13.9, 29.98, " Thank you."),
                        (30.0, 59.98, " Thank you.")]
    r = stt.transcribe(audio, "en")
    assert r["segments"] == [{"start": 0.0, "end": 13.9, "text": "Hello there."}]
    assert (r["text"], r["txt"]) == ("Hello there.", "Hello there.\n")


def test_a_word_after_a_long_silence_is_kept(whisper):
    # Whisper starts a window's first segment at 0:00 however late the speech comes: 12 s of silence, then "Yes."
    whisper.segments = [(0.0, 12.5, " Yes.")]
    audio = np.concatenate([np.zeros(12 * 16000, np.float32), seconds(0.5), np.zeros(15 * 16000, np.float32)])
    assert stt.transcribe(audio, "en")["segments"] == [{"start": 0.0, "end": 12.5, "text": "Yes."}]


def test_a_segment_running_past_the_end_ends_at_the_end(whisper):
    whisper.segments = [(0.0, 4.0, " Hello"), (4.0, 29.98, " there.")]
    r = stt.transcribe(seconds(10), "en")
    assert [(s["start"], s["end"]) for s in r["segments"]] == [(0.0, 4.0), (4.0, 10.0)]
    assert r["text"] == "Hello there." and "00:00:10,000" in r["srt"]


@pytest.mark.parametrize("after, end", [(0, 15.6), (0.1, 45.4)], ids=["as found", "with 0.1 s more"])
def test_a_line_made_up_in_the_last_moment_is_dropped(whisper, after, end):
    # measured: a Russian take ends 0.1 s after its last word, and Whisper writes "Продолжение следует..." ("To be
    # continued...") there, running on to 45.4 s; the word's fade lends it the 3 heard frames it needs, and its 18
    # letters get 0.18 s, or 0.28 s with 0.1 s more silence
    whisper.segments = [(0.0, 15.42, " Утро."), (15.42, end, " Продолжение следует...")]
    audio = np.concatenate([seconds(15.48), np.zeros(1920 + int(after * 16000), np.float32)])
    assert stt.transcribe(audio, "ru")["text"] == "Утро."


def test_a_made_up_line_squeezed_by_word_times_is_dropped_though_silence_follows(whisper):
    # measured with word times, as Dub transcribes: Whisper fits that line into 15.40-15.52 with up to 0.5 s of
    # silence after the take, so it is judged by its own span, not by the time left in the file
    whisper.segments = [(0.0, 15.4, " Утро."), (15.4, 15.52, " Продолжение следует...")]
    audio = np.concatenate([seconds(15.48), np.zeros(int(0.62 * 16000), np.float32)])  # the take, then 0.5 s more
    assert stt.transcribe(audio, "ru", words=True)["text"] == "Утро."


@pytest.mark.parametrize("sentence, reply, span, language", [(" Buenos días.", " Sí.", 0.12, "es"),
                                                             (" Bonjour.", " Oui.", 0.14, "fr")], ids=["es", "fr"])
def test_a_quick_reply_right_after_a_sentence_is_kept(whisper, sentence, reply, span, language):
    # measured: two of the shortest spans Whisper gave real speech, 0.1 s after a sentence, the clip ending right after
    whisper.segments = [(0.0, 0.9, sentence), (1.02, 1.02 + span, reply)]
    audio = np.concatenate([seconds(0.9), np.zeros(1600, np.float32), seconds(0.2)])
    assert stt.transcribe(audio, language)["text"] == (sentence + reply).strip()


def test_speech_at_340_words_a_minute_is_kept(whisper):
    # 66 letters in 2.08 s, 32 a second: macOS say at 340 words a minute
    text = " I walked slowly along the river, listening to the birds and the sound of the water."
    whisper.segments = [(0.0, 2.08, text)]
    assert stt.transcribe(seconds(2.1), "en")["text"] == text.strip()


def test_a_long_reply_squeezed_after_fast_talk_is_kept(whisper):
    # measured: after a passage read at 300 words a minute and a 1 s pause, Whisper's word times gave the 1.29 s
    # "Vanzelfsprekend." only 0.28 s, 54 letters a second; its 7 heard frames are more than a word's fade lends
    whisper.segments = [(0.0, 8.7, " Het was een rustige ochtend."), (10.6, 10.88, " Vanzelfsprekend.")]
    audio = np.concatenate([seconds(8.7), np.zeros(16000, np.float32), seconds(1.29), np.zeros(8000, np.float32)])
    assert stt.transcribe(audio, "nl", words=True)["text"] == "Het was een rustige ochtend. Vanzelfsprekend."


@pytest.mark.parametrize("reply, line, start, end, language", [
    (" Teşekkürler.", " İzlediğiniz için teşekkür ederim.", 16.48, 17.06, "tr"),
    (" Teşekkürler.", " İzlediğiniz için teşekkür ederim.", 16.52, 17.1, "tr"),
    (" Thanks.", " See you next time.", 16.52, 16.8, "en")], ids=["a hair under", "a hair over", "14 letters"])
def test_a_made_up_line_at_exactly_the_limit_is_dropped_however_the_floats_fall(whisper, reply, line, start, end,
                                                                                 language):
    # measured with word times: "Teşekkürler." fades, and Whisper writes "Thank you for watching" in Turkish over the
    # fade, 29 letters in 0.58 s. Its times are 0.02 s apart, so exactly 50 a second happens; as floats 17.06 - 16.48
    # is a hair under 0.58, 17.1 - 16.52 a hair over, and 50 * 0.28 a hair over 14
    whisper.segments = [(15.0, start, reply), (start, end, line)]
    audio = np.concatenate([seconds(16.6), np.zeros(9600, np.float32)])  # heard 3 or 4 in the fade
    assert stt.transcribe(audio, language, words=True)["text"] == reply.strip()


def test_auto_detects_the_language_where_the_speech_is(whisper):
    # Whisper by itself detects from the first 30 s: a quiet intro made it pick English and translate the Spanish
    whisper.language = "es"
    r = stt.transcribe(np.concatenate([np.zeros(31 * 16000, np.float32), seconds(5)]), "auto")
    assert whisper.heard == [True]  # it listened to 30 s holding the speech, not the quiet intro
    assert [kw["language"] for _, kw in whisper.calls] == ["es"] and r["language"] == "es"


def test_a_chosen_language_is_not_detected(whisper):
    stt.transcribe(seconds(2), "fr")
    assert whisper.heard == [] and whisper.calls[0][1]["language"] == "fr"


def test_long_audio_goes_to_whisper_in_chunks(whisper, monkeypatch):
    # Whisper builds the spectrogram of all it is given at once: hours of audio would take GBs before window one
    monkeypatch.setattr(stt, "CHUNK_S", 60)
    audio, seen = seconds(150), []
    r = stt.transcribe(audio, "en", progress=lambda f, m: seen.append(f))
    chunks = [a for a, _ in whisper.calls]
    assert len(chunks) == 3 and max(map(len, chunks)) <= 60 * 16000
    assert np.array_equal(np.concatenate(chunks), audio)  # nothing lost or repeated at the cuts
    starts = np.cumsum([0] + [len(c) for c in chunks[:-1]]) / 16000
    assert [s["start"] for s in r["segments"]] == pytest.approx(starts, abs=0.001)  # times are the file's
    assert r["text"] == "Hello there. Hello there. Hello there."
    assert seen[1:] == sorted(seen[1:]) and seen[-1] == 1.0  # one progress across all chunks


def test_a_line_made_up_at_a_chunk_cut_ends_at_the_cut(whisper, monkeypatch):
    # measured on a 629 s file: Whisper wrote "To be continued..." in the last moment of the first chunk and ran it
    # 30 s on, where the next chunk's speech lent it 672 heard frames; cut at its chunk's end, as a file's end cuts it,
    # it is 18 letters in 0.15 s heard only in the last word's fade
    monkeypatch.setattr(stt, "CHUNK_S", 60)
    whisper.segments = [(0.0, 59.82, " Утро."), (59.82, 89.8, " Продолжение следует...")]
    r = stt.transcribe(seconds(100), "ru")
    assert len(whisper.calls[0][0]) == 959488  # the first chunk ends at 59.968 s, between two syllables
    assert r["text"] == "Утро. Утро."


def test_transcribe_with_words_keeps_their_times(whisper, monkeypatch):
    monkeypatch.setattr(stt, "CHUNK_S", 60)
    audio = seconds(100)
    plain = stt.transcribe(audio, "en")
    assert [kw["word_timestamps"] for _, kw in whisper.calls] == [False, False]
    assert not any("words" in s for s in plain["segments"])
    r = stt.transcribe(audio, "en", words=True)
    assert [kw["word_timestamps"] for _, kw in whisper.calls[2:]] == [True, True]
    second = len(whisper.calls[2][0]) / 16000  # where the second chunk starts
    assert [s["words"] for s in r["segments"]] == [
        [{"start": 0.0, "end": 0.6, "word": " Hello"}, {"start": 0.7, "end": 1.5, "word": " there."}],
        [{"start": pytest.approx(second, abs=1e-3), "end": pytest.approx(second + 0.6, abs=1e-3), "word": " Hello"},
         {"start": pytest.approx(second + 0.7, abs=1e-3), "end": pytest.approx(second + 1.5, abs=1e-3),
          "word": " there."}]]
    assert {k: v for k, v in r.items() if k != "segments"} == {k: v for k, v in plain.items() if k != "segments"}


@pytest.fixture
def fake_ffmpeg(tmp_path, monkeypatch):
    def install(script):
        exe = tmp_path / "ffmpeg"
        exe.write_text(f"#!/bin/sh\n{script}\n")
        exe.chmod(0o755)
        monkeypatch.setenv("VS_FFMPEG", str(exe))
    return install


def test_cancel_stops_reading_the_file(whisper, media, fake_ffmpeg):
    fake_ffmpeg("exec head -c 400000000 /dev/zero")  # 400 MB of decoded audio, as a long file would give
    with pytest.raises(RpcError) as e:
        stt.transcribe(media["text"], cancelled=lambda: True)
    assert code(e) == "cancelled" and whisper.calls == []


def test_longer_than_the_limit_is_too_long(whisper, media, monkeypatch):
    monkeypatch.setattr(stt, "MAX_S", 1)
    with pytest.raises(RpcError) as e:
        stt.transcribe(media["stereo_44k"])  # 2 s
    assert code(e) == "too_long" and whisper.calls == []


def test_ffmpeg_that_hangs_is_stopped(whisper, media, fake_ffmpeg, monkeypatch):
    monkeypatch.setattr(stt, "DECODE_TIMEOUT", 0.5)
    fake_ffmpeg("exec sleep 10")
    started = time.time()
    with pytest.raises(RpcError) as e:
        stt.transcribe(media["text"])
    assert code(e) == "unreadable_audio" and time.time() - started < 5


def test_mlx_cache_is_emptied_afterwards(whisper):
    # MLX keeps freed buffers for reuse: the biggest transcription so far would stay in memory while idle
    import mlx.core as mx
    stt.transcribe(seconds(1), "en", progress=lambda f, m: mx.eval(mx.zeros(1 << 20) + 1))
    mx.synchronize()  # a buffer is freed once the GPU work that used it is done
    assert mx.get_cache_memory() == 0


# --- progress, cancel, lock --------------------------------------------------------

def test_progress_loading_first_then_increasing_fractions(whisper):
    seen = []
    stt.transcribe(seconds(65), progress=lambda f, m: seen.append((f, m)))
    assert seen[0] == (0, "Loading model")
    fractions = [f for f, _ in seen[1:]]
    assert fractions == sorted(fractions) and len(fractions) == 3 and fractions[-1] == 1.0
    assert fractions[0] == pytest.approx(3000 / 6500)


def test_cancel_stops_at_the_next_window_and_releases_the_lock(whisper):
    seen = []
    with pytest.raises(RpcError) as e:
        stt.transcribe(seconds(95), progress=lambda f, m: seen.append(f), cancelled=lambda: len(seen) > 1)
    assert code(e) == "cancelled"
    assert seen == [0, pytest.approx(3000 / 9500)]  # Loading model, one window, then stopped
    assert not stt.busy()
    assert stt.transcribe(seconds(1))["text"] == "Hello there."  # the next one works


def test_cancel_before_the_first_window(whisper):
    with pytest.raises(RpcError) as e:
        stt.transcribe(seconds(5), cancelled=lambda: True)
    assert code(e) == "cancelled"
    assert not stt.busy()


def test_busy_while_running(whisper):
    whisper.gate = threading.Event()
    assert not stt.busy()
    t, box = run_in_thread(lambda: stt.transcribe(seconds(1)))
    assert whisper.inside.wait(5)
    assert stt.busy()
    whisper.gate.set()
    t.join(5)
    assert box["result"]["text"] == "Hello there."
    assert not stt.busy()


def test_second_waits_for_the_first_then_runs(whisper):
    whisper.gate = threading.Event()
    first, box1 = run_in_thread(lambda: stt.transcribe(seconds(1)))
    assert whisper.inside.wait(5)
    seen = []
    second, box2 = run_in_thread(lambda: stt.transcribe(seconds(1), progress=lambda f, m: seen.append((f, m))))
    time.sleep(0.3)
    assert seen == [WAITING] and len(whisper.calls) == 1
    whisper.gate.set()
    first.join(5), second.join(5)
    assert "result" in box1 and "result" in box2
    assert seen[:2] == [WAITING, (0, "Loading model")] and len(whisper.calls) == 2


def test_cancel_while_waiting(whisper):
    whisper.gate = threading.Event()
    first, _ = run_in_thread(lambda: stt.transcribe(seconds(1)))
    assert whisper.inside.wait(5)
    stop = threading.Event()
    second, box = run_in_thread(lambda: stt.transcribe(seconds(1), cancelled=stop.is_set))
    time.sleep(0.2)
    stop.set()
    second.join(2)
    assert box["error"].code == "cancelled"
    whisper.gate.set()
    first.join(5)
    assert len(whisper.calls) == 1 and not stt.busy()


def wait_for(cond, seconds=5):
    deadline = time.time() + seconds
    while not cond() and time.time() < deadline:
        time.sleep(0.02)
    return cond()


def test_a_waiting_transcription_names_a_dub_stage_that_takes_whisper_next(whisper):
    seen, stop = [], threading.Event()
    assert stt._lock.acquire(timeout=5)  # another transcription
    try:
        t, box = run_in_thread(lambda: stt.transcribe(seconds(1), progress=lambda f, m: seen.append(m),
                                                      cancelled=stop.is_set))
        assert wait_for(lambda: seen)
        assert models.analyzing.acquire(timeout=5)  # a dub's stage, next in line for Whisper
        kind, models.analyzing_kind[0] = models.analyzing_kind[0], "dub"
        try:
            wait_for(lambda: len(seen) == 2)
            stop.set()
            t.join(5)
        finally:
            models.analyzing_kind[0] = kind
            models.analyzing.release()
    finally:
        stt._lock.release()
    assert seen == ["Waiting for another transcription to finish", "Waiting for Dub to finish"]
    assert box["error"].code == "cancelled"


def test_shim_is_removed_afterwards(whisper):
    mod = importlib.import_module("mlx_whisper.transcribe")
    before = mod.tqdm
    stt.transcribe(seconds(1))
    assert mod.tqdm is before


# --- stt.languages ---------------------------------------------------------------

def test_languages_rpc():
    out = []
    rpc.handle({"id": 1, "method": "stt.languages"}, send=out.append)
    langs = out[0]["result"]
    assert {"code": "en", "name": "English"} in langs and {"code": "es", "name": "Spanish"} in langs
    assert [l["name"] for l in langs] == sorted(l["name"] for l in langs)
    assert len(langs) == len({l["code"] for l in langs}) == 100


# --- the real model (opt-in: VS_TEST_MODELS_DIR) ---------------------------------

def real_models_dir():
    d = os.environ.get("VS_TEST_MODELS_DIR")
    return Path(d) if d and (Path(d) / MODEL / ".complete").exists() else None


@pytest.fixture
def real_model(monkeypatch):
    d = real_models_dir()
    if d is None:
        pytest.skip("set VS_TEST_MODELS_DIR to a models dir with whisper-large-v3-turbo installed")
    monkeypatch.setenv("VS_MODELS_DIR", str(d))  # read only: transcription never writes to it
    monkeypatch.delenv("VS_FFMPEG", raising=False)


ENGLISH = ("Hello, this is a short test recording for the voice studio. I am reading a few sentences so the clip "
           "is longer than 10 seconds. The quick brown fox jumps over the lazy dog, and then it rests in the warm "
           "afternoon sun.")
SPANISH = "Hola, me llamo Ana y hoy vamos a probar el estudio de voz en mi ordenador."


@pytest.fixture(scope="module")
def speech(tmp_path_factory):
    """Spoken fixtures made with macOS `say`, like the hand-made me.aiff / es.aiff / clip.mp4."""
    if real_models_dir() is None or not shutil.which("say"):
        pytest.skip("real-model fixtures need VS_TEST_MODELS_DIR and macOS `say`")
    d = tmp_path_factory.mktemp("speech")
    subprocess.run(["say", "-o", str(d / "me.aiff"), ENGLISH], check=True)
    subprocess.run(["say", "-v", "Eddy (Spanish (Spain))", "-o", str(d / "es.aiff"), SPANISH], check=True)
    subprocess.run(["say", "-v", "Eddy (Spanish (Spain))", "-o", str(d / "si.aiff"), "Sí."], check=True)
    subprocess.run(["say", "-o", str(d / "yes.aiff"), "Yes."], check=True)
    me, es = d / "me.aiff", d / "es.aiff"
    then = ["-filter_complex", "[0][1]concat=n=2:v=0:a=1"]
    return {"me": me, "es": es, "si": d / "si.aiff",
            "me3": ffmpeg(d / "me3.wav", "-i", me, "-i", me, "-i", me, "-filter_complex", "concat=n=3:v=0:a=1"),
            "clip": ffmpeg(d / "clip.mp4", "-f", "lavfi", "-i", "color=c=gray:size=64x64:rate=10", "-i", me,
                           "-c:v", "mpeg4", "-shortest"),
            "wav16k": ffmpeg(d / "me16k.wav", "-i", me, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le"),
            # the speech (14.7 s), then silence to 31 s / 20 s of quiet room noise: the last window has no speech
            "then silence": ffmpeg(d / "me31.wav", "-i", me, "-af", "apad=whole_dur=31"),
            "late word": ffmpeg(d / "yes_late.wav", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=12",
                                "-i", d / "yes.aiff", "-filter_complex", "[0][1]concat=n=2:v=0:a=1,apad=pad_dur=15"),
            "then quiet noise": ffmpeg(d / "me_tail.wav", "-i", me, "-f", "lavfi", "-i",
                                       "anoisesrc=color=pink:amplitude=0.003:d=20:seed=3", *then),
            # 31 s of quiet room noise / 30 s of a chord, then the Spanish: Whisper alone detects from the first 30 s
            "quiet intro": ffmpeg(d / "quiet_es.wav", "-f", "lavfi", "-i",
                                  "anoisesrc=color=pink:amplitude=0.001:d=31:seed=4", "-i", es, *then),
            "chord intro": ffmpeg(d / "chord_es.wav", "-f", "lavfi", "-i", "aevalsrc=0.1*(sin(2*PI*262*t)+"
                                  "sin(2*PI*330*t)+sin(2*PI*392*t))*(0.6+0.4*sin(4*PI*t)):s=16000:d=30", "-i", es, *then),
            "over music": ffmpeg(d / "me_music.wav", "-i", me, "-f", "lavfi", "-i",
                                 "aevalsrc=0.15*sin(2*PI*t*(330+110*mod(floor(t*4)\\,5))):s=16000:d=20",
                                 "-filter_complex", "[0][1]amix=inputs=2:duration=first:normalize=0")}


def pcm16k(path):
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


@pytest.mark.model
def test_real_english(real_model, speech):
    import mlx.core as mx
    r = stt.transcribe(speech["me"])
    assert r["language"] == "en"
    assert "voice studio" in r["text"].lower()
    assert r["segments"] and r["srt"].startswith("1\n00:00:00,000 --> ")
    assert mx.get_cache_memory() == 0  # nothing kept for reuse while idle; the weights are active memory


@pytest.mark.model
@pytest.mark.parametrize("kind", ["then silence", "then quiet noise"])
def test_real_no_words_made_up_after_the_speech(real_model, speech, kind):
    r = stt.transcribe(speech[kind])
    assert "quick brown fox" in r["text"].lower() and "thank" not in r["text"].lower()  # not "Thank you."
    assert r["segments"][-1]["end"] <= 15  # the speech ends at 14.7 s


@pytest.mark.model
def test_real_dictation_ending_in_silence_gets_no_made_up_words(real_model, speech):
    me = pcm16k(speech["wav16k"])
    r = stt.transcribe(np.concatenate([me, me, np.zeros(int(4.7 * 16000), np.float32)]))  # 34 s, as /api/stt gets it
    assert r["text"].lower().count("quick brown fox") == 2 and "thank" not in r["text"].lower()


@pytest.mark.model
def test_real_repeated_speech_is_never_sampled(real_model, speech, monkeypatch):
    # repeated speech fails Whisper's anti-loop check at every temperature, so its last, hottest try was kept; and
    # mlx-whisper's compiled sampler freezes its noise when first used: "hello OF and then" in one process, not the next
    import mlx_whisper.decoding
    monkeypatch.setattr(mlx_whisper.decoding, "categorical", lambda *a: pytest.fail("Whisper fell back to sampling"))
    me = pcm16k(speech["wav16k"])
    assert stt.transcribe(np.concatenate([me, me]))["text"].lower().count("quick brown fox") == 2


@pytest.mark.model
@pytest.mark.parametrize("kind", ["quiet intro", "chord intro"])
def test_real_spanish_after_an_intro_stays_spanish(real_model, speech, kind):
    r = stt.transcribe(speech[kind], "auto")
    assert r["language"] == "es" and "hola" in r["text"].lower()  # not English, not translated
    assert r["segments"][0]["start"] >= 29  # and nothing made up over the intro ("Gracias.", "Thank you.")


@pytest.mark.model
def test_real_one_short_word_is_heard(real_model, speech):
    assert stt.transcribe(speech["si"], "es")["text"].strip("¡!¿?. ").lower() in ("sí", "si")


@pytest.mark.model
def test_real_a_word_after_a_long_silence_is_kept(real_model, speech):
    # Whisper gives it the segment 0:00-0:12.4: most of that is silence, but the word is there
    assert stt.transcribe(speech["late word"], "en")["text"].strip(". ").lower() == "yes"


@pytest.mark.model
def test_real_speech_over_music_is_kept(real_model, speech):
    assert "quick brown fox" in stt.transcribe(speech["over music"])["text"].lower()


@pytest.mark.model
def test_real_spanish_is_detected(real_model, speech):
    assert stt.transcribe(speech["es"], "auto")["language"] == "es"


@pytest.mark.model
def test_real_video(real_model, speech):
    r = stt.transcribe(speech["clip"])
    assert r["language"] == "en" and "quick brown fox" in r["text"].lower()


@pytest.mark.model
@pytest.mark.parametrize("kind", ["silence", "chord with tremolo"])
def test_real_nothing_whisper_makes_up_over_no_speech_is_kept(real_model, sounds, kind, monkeypatch):
    # made to run, as it does over a file's quiet stretches: it wrote "Thank you." / "The" here (measured 2026-12-25)
    real = stt._speech

    def one_frame_heard(audio):
        speech, level = real(audio)
        assert not speech.any()
        speech[-1] = True
        return speech, level
    monkeypatch.setattr(stt, "_speech", one_frame_heard)
    audio = np.zeros(3 * 16000, np.float32) if kind == "silence" else sounds[kind]
    assert stt.transcribe(audio, "en")["text"] == ""


@pytest.mark.model
def test_real_progress_fractions_increase(real_model, speech):
    seen = []
    r = stt.transcribe(speech["me3"], progress=lambda f, m: seen.append((f, m)))
    fractions = [f for f, m in seen if m != "Loading model"]
    assert seen[0] == (0, "Loading model")
    assert len(fractions) >= 2 and fractions == sorted(fractions) and fractions[-1] == 1.0
    assert r["text"].lower().count("quick brown fox") >= 2


@pytest.mark.model
def test_real_cancel_after_first_progress(real_model, speech):
    seen = []
    with pytest.raises(RpcError) as e:
        stt.transcribe(speech["me3"], progress=lambda f, m: seen.append(f), cancelled=lambda: len(seen) > 1)
    assert code(e) == "cancelled"
    assert len(seen) == 2 and 0 < seen[1] < 1
    assert not stt.busy()
