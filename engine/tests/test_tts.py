import json, os, re, shutil, subprocess, sys, threading, time, types, unicodedata, wave, weakref
from pathlib import Path
import numpy as np
import pytest

from test_stt import ENGLISH
from voicestudio_engine import changer, design, dub, rpc, stt, tts
from voicestudio_engine.rpc import RpcError

DOCS = Path(__file__).resolve().parents[2] / "docs"
TTS_MODELS = ("chatterbox-mlx-v3", "s3tokenizer-v2", "chatterbox-multilingual")


class FakeBackend:
    """Stands in for one loaded TTS model: 10 ms of audio per character. `gate`, if set, holds every take until set."""
    instances = weakref.WeakSet()  # every fake still in memory, of both kinds
    loads, takes, gate, inside = [], [], None, threading.Event()

    def __init__(self):
        assert not FakeBackend.instances, "the other backend is still in memory"
        FakeBackend.instances.add(self)
        FakeBackend.loads.append(self.kind)

    def generate(self, text, language, reference, exaggeration):
        FakeBackend.takes.append((self.kind, text, language, Path(reference), exaggeration))
        FakeBackend.inside.set()
        if FakeBackend.gate:
            assert FakeBackend.gate.wait(5)
        return np.full(len(text) * 240, 0.1, np.float32)


class FakeMlx(FakeBackend):
    kind = "mlx"


class FakeTorch(FakeBackend):
    kind = "torch"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    for mid in TTS_MODELS:
        (tmp_path / "models" / mid).mkdir(parents=True)
        (tmp_path / "models" / mid / ".complete").touch()
    monkeypatch.setenv("VS_MODELS_DIR", str(tmp_path / "models"))
    return tmp_path / "models"


@pytest.fixture
def fake(installed, monkeypatch):
    monkeypatch.setattr(tts, "_Mlx", FakeMlx)
    monkeypatch.setattr(tts, "_Torch", FakeTorch)
    FakeBackend.loads, FakeBackend.takes, FakeBackend.gate = [], [], None
    FakeBackend.inside = threading.Event()
    yield FakeBackend
    if FakeBackend.gate:
        FakeBackend.gate.set()  # never leave a test thread blocked
    tts._unload()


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


# --- languages and routing ----------------------------------------------------------

def test_routing_is_the_quality_tables_final_block():
    block = re.search(r"```python\nROUTING = (\{.*?\})\n```", (DOCS / "tts-language-quality.md").read_text()).group(1)
    assert tts.ROUTING == json.loads(block)
    assert set(tts.LANGUAGES) == set(tts.ROUTING) and len(tts.LANGUAGES) == 23


def test_limited_quality_where_the_routed_backend_erred_above_035():
    results = json.loads((DOCS / "tts-language-quality.json").read_text())["results"]
    error = {"mlx": results["mlx-rp1.2"], "torch": results["torch"]}
    assert tts.QUALITY_LIMITED == {c for c, b in tts.ROUTING.items() if error[b][c]["error"] > 0.35} == {"he"}


def test_required_models():
    assert tts.required_models("en") == ["chatterbox-mlx-v3", "s3tokenizer-v2"]
    assert tts.required_models("sw") == ["chatterbox-mlx-v3", "s3tokenizer-v2", "chatterbox-multilingual"]


def test_languages_rpc(installed):
    (installed / "chatterbox-multilingual" / ".complete").unlink()
    out = []
    rpc.handle({"id": 1, "method": "tts.languages"}, send=out.append)
    langs = {l["code"]: l for l in out[0]["result"]}
    assert [l["name"] for l in out[0]["result"]] == sorted(tts.LANGUAGES.values())
    assert langs["en"] == {"code": "en", "name": "English", "backend": "mlx", "models": tts.required_models("en"),
                           "installed": True, "seconds_per_char": tts.SECONDS_PER_CHAR["mlx"], "quality": "good",
                           "translation": "good"}
    assert langs["sw"]["backend"] == "torch" and langs["sw"]["installed"] is False
    assert langs["sw"]["seconds_per_char"] == tts.SECONDS_PER_CHAR["torch"] > tts.SECONDS_PER_CHAR["mlx"] > 0
    assert langs["he"]["quality"] == "limited"
    # Dub's translator into Swahili changed the meaning of 8 of 20 lines (check batch 2): the page warns of it
    assert {c for c, l in langs.items() if l["translation"] == "limited"} == {"sw"}


# --- split_text ----------------------------------------------------------------------

def test_split_paragraphs_at_blank_lines():
    text = "  First one.\nStill first.\n\n\n  \nSecond.\r\n\r\nThird.  \n\n \n"
    assert tts.split_text(text) == ["First one.\nStill first.", "Second.", "Third."]
    assert tts.split_text(" \n\n \t ") == []


@pytest.mark.parametrize("nothing", ["* * *", "***", "—", "🎉👍🏽🎉", "...", "# # #", "~ ~ ~"])
def test_a_paragraph_with_nothing_to_say_is_dropped(nothing):
    # a scene break or an emoji line used to be spoken as made-up words
    text = f"The first scene ends here.\n\n{nothing}\n\nThe second scene begins at dawn."
    assert tts.split_text(text) == ["The first scene ends here.", "The second scene begins at dawn."]
    assert tts.split_text(nothing) == []
    assert tts.split_text("Chapter 1\n\n1.\n\n2") == ["Chapter 1", "1.", "2"]  # a digit is said


def test_a_paragraph_within_300_stays_whole():
    para = ("This is a sentence. " * 15).strip()
    assert len(para) == 299 and tts.split_text(para) == [para]


def sentences(n, words=6):
    return " ".join(f"Sentence {i} has " + "some " * (words - 4) + "words." for i in range(n))


def test_a_long_paragraph_is_cut_at_sentence_ends():
    para = sentences(40)
    pieces = tts.split_text(para)
    assert len(pieces) > 1 and all(len(p) <= 300 for p in pieces)
    assert all(p.endswith(".") for p in pieces)
    assert " ".join(pieces) == para  # nothing lost or changed
    assert len(pieces[0]) > 300 - 40  # filled up, not one sentence per piece


def test_cjk_sentence_ends_and_line_breaks_cut():
    zh = "今天天气很好，所以我们去公园散步。" * 30
    pieces = tts.split_text(zh)
    assert all(len(p) <= 300 and p.endswith("。") for p in pieces) and "".join(pieces) == zh
    lines = "\n".join(["a line of a poem without an end"] * 20)
    assert all(len(p) <= 300 for p in tts.split_text(lines)) and "\n".join(tts.split_text(lines)) == lines


@pytest.mark.parametrize("sentence, mark", [
    ("यह एक परीक्षण वाक्य है जो काफी लंबा है।", "।"),  # Hindi danda: a sentence end
    ("هل هذه جملة اختبار طويلة بما فيه الكفاية؟", "؟"),  # Arabic question mark: a sentence end
    ("هذه جملة اختبار طويلة بما فيه الكفاية،", "،"),  # Arabic comma: a clause end
])
def test_hindi_and_arabic_marks_end_pieces(sentence, mark):
    # cut at a space instead, half a sentence became its own take and mlx-audio added a "." to it
    para = " ".join([sentence] * 10)
    pieces = tts.split_text(para)
    assert len(pieces) > 1 and all(p.endswith(mark) for p in pieces) and " ".join(pieces) == para


@pytest.mark.parametrize("abbreviation", ["Dr.", "Mrs.", "St.", "J."])
def test_titles_and_initials_do_not_end_a_sentence(abbreviation):
    head = "Done. Then " + abbreviation  # the piece would otherwise end right after the abbreviation
    para = "y " * ((298 - len(head)) // 2) + head + " Smith arrived. " + "More words here. " * 10
    assert tts.split_text(para)[0].endswith("Done.")


def test_a_sentence_over_300_is_cut_between_words_never_inside_one():
    words = [f"word{i}" for i in range(400)]
    pieces = tts.split_text(" ".join(words))
    assert all(len(p) <= 300 for p in pieces)
    assert [w for p in pieces for w in p.split()] == words


def test_a_long_sentence_prefers_a_clause_end():
    para = "a " * 100 + "then a comma, " + "b " * 100
    assert tts.split_text(para)[0].endswith("comma,")


def test_a_cjk_piece_holds_about_as_much_speech_as_300_english_letters():
    # One take of 238 Chinese characters lost its place (phrases dropped and repeated); 105 were word-perfect. A Han
    # character, kana or hangul syllable takes about 3 English letters' time to say (measured 3.4, 2.3 and 2.7).
    zh = "春天来了，公园里的花都开了。孩子们在草地上奔跑，老人们坐在长椅上聊天。" * 8
    pieces = tts.split_text(zh)
    assert "".join(pieces) == zh and all(p.endswith("。") for p in pieces)
    assert [len(p) for p in pieces] == [105, 105, 70]  # three sentence pairs fill a piece: 93 Han characters
    ja = "春になると、公園の桜がいっせいに咲き始めます。" * 20
    assert max(len(p) for p in tts.split_text(ja)) == 92
    ko = "봄이 오면 공원에는 벚꽃이 활짝 핍니다. " * 20
    assert max(len(p) for p in tts.split_text(ko)) == 114
    assert tts.split_text("我" * 99 + "，" + "我" * 10) == ["我" * 99 + "，", "我" * 10]  # 298 letters' time, then 30


def test_cjk_without_punctuation_is_cut_between_characters():
    zh = "我们去公园散步" * 100
    pieces = tts.split_text(zh)
    assert all(len(p) <= 300 for p in pieces) and "".join(pieces) == zh


def test_a_word_over_300_stays_whole():
    word = "x" * 301
    assert tts.split_text(f"Short start. {word} end") == ["Short start.", word, "end"]


@pytest.mark.parametrize("mark", ["。", "！", "，", "、"])
def test_a_stop_right_after_the_300th_character_never_makes_a_longer_piece(mark):
    # a CJK stop needs no space after it: one at index 300 used to end a 301-character piece, which was then refused
    text = "word " * 59 + "words" + mark + " and then some more words" * 5
    assert all(len(p) <= 300 for p in tts.split_text(text))
    assert all(len(p) <= 300 for p in tts.split_text("我" * 12 + "今天天气很好，所以我们去公园散步。" * 40))


# --- synthesize: checks before any work --------------------------------------------

@pytest.mark.parametrize("language", ["xx", "EN", "english", "", None])
def test_bad_language(fake, language):
    with pytest.raises(RpcError) as e:
        tts.synthesize("Hello.", language, None)
    assert code(e) == "bad_language"
    assert fake.loads == []


def test_model_missing_names_what_to_download(fake, installed):
    for mid in TTS_MODELS:
        (installed / mid / ".complete").unlink()
    with pytest.raises(RpcError) as e:
        tts.synthesize("Hello.", "en", None)
    assert code(e) == "model_missing"
    assert str(e.value) == "Download Chatterbox Multilingual and Chatterbox speech tokenizer in Models first."
    (installed / "chatterbox-mlx-v3" / ".complete").touch()
    (installed / "s3tokenizer-v2" / ".complete").touch()
    assert tts.synthesize("Hello.", "en", None).size  # the slower model is only for its own languages
    with pytest.raises(RpcError) as e:
        tts.synthesize("Habari.", "sw", None)
    assert str(e.value) == "Download Chatterbox (high quality, slower) in Models first."
    assert fake.loads == ["mlx"]


def test_text_too_long_when_a_word_is_over_300(fake):
    with pytest.raises(RpcError) as e:
        tts.synthesize("Fine. " + "x" * 301, "en", None)
    assert code(e) == "text_too_long"
    assert fake.loads == []


@pytest.mark.parametrize("text", [" \n\n ", "* * *", "🎉\n\n***"])
def test_empty_text(fake, text):
    with pytest.raises(RpcError) as e:
        tts.synthesize(text, "en", None)
    assert code(e) == "empty_text"
    assert fake.loads == []


@pytest.mark.parametrize("value", [0.2, 1.01, float("nan"), "0.5", None, True])
def test_bad_expressiveness(fake, value):
    with pytest.raises(RpcError) as e:
        tts.synthesize("Hello.", "en", None, expressiveness=value)
    assert code(e) == "bad_params"
    assert fake.loads == []


def test_deleted_reference_is_not_found(fake, tmp_path):
    with pytest.raises(RpcError) as e:
        tts.synthesize("Hello.", "en", tmp_path / "gone" / "reference.wav")
    assert code(e) == "not_found"


def test_voice_deleted_while_the_model_loads_is_not_found(fake, monkeypatch, tmp_path):
    reference = tmp_path / "voice" / "reference.wav"
    reference.parent.mkdir()
    reference.write_bytes(b"RIFF")

    class DeletedWhileLoading(FakeMlx):  # a load takes seconds: the library may trash the voice meanwhile
        def __init__(self):
            super().__init__()
            shutil.rmtree(reference.parent)

        def generate(self, text, language, reference, exaggeration):
            open(reference, "rb")  # what the real models do first: read the voice

    monkeypatch.setattr(tts, "_Mlx", DeletedWhileLoading)
    with pytest.raises(RpcError) as e:
        tts.synthesize("Hello.", "en", reference)
    assert code(e) == "not_found"


# --- synthesize: the work -------------------------------------------------------------

def test_routes_each_language_to_its_backend(fake, tmp_path):
    ref = tmp_path / "reference.wav"
    ref.touch()
    a = tts.synthesize("Hello there.", "en", ref, expressiveness=0.75)
    assert a.dtype == np.float32 and a.ndim == 1 and len(a) == len("Hello there.") * 240
    tts.synthesize("Habari.", "sw", ref)
    assert fake.takes == [("mlx", "Hello there.", "en", ref, 0.75), ("torch", "Habari.", "sw", ref, 0.5)]


def test_studio_default_when_no_reference(fake):
    tts.synthesize("Hello.", "en", None)
    assert fake.takes[0][3] == tts.STUDIO_DEFAULT


def test_one_backend_in_memory_at_a_time(fake):
    # FakeBackend refuses to load while the other is still referenced
    for language in ("en", "en", "sw", "fr", "sw", "da"):
        tts.synthesize("Hello.", language, None)
    assert fake.loads == ["mlx", "torch", "mlx", "torch"]


def test_long_text_is_spoken_piece_by_piece(fake):
    text = sentences(40)
    audio = tts.synthesize(text, "en", None)
    pieces = tts.split_text(text)
    assert [t[1] for t in fake.takes] == pieces
    assert len(audio) == sum(len(p) * 240 for p in pieces) + (len(pieces) - 1) * int(0.2 * tts.RATE)  # 0.2 s gaps


def test_cancel_between_pieces(fake):
    with pytest.raises(RpcError) as e:
        tts.synthesize(sentences(40), "en", None, cancelled=lambda: len(fake.takes) == 1)
    assert code(e) == "cancelled"
    assert len(fake.takes) == 1


def test_one_synthesis_at_a_time(fake):
    fake.gate = threading.Event()
    first, _ = run_in_thread(lambda: tts.synthesize("First.", "en", None))
    assert fake.inside.wait(5)
    second, box = run_in_thread(lambda: tts.synthesize("Second.", "en", None))
    second.join(0.3)
    assert second.is_alive() and [t[1] for t in fake.takes] == ["First."]
    fake.gate.set()
    first.join(5)
    second.join(5)
    assert "result" in box and [t[1] for t in fake.takes] == ["First.", "Second."]


def test_cancel_while_waiting_for_the_other_synthesis(fake):
    fake.gate, stop = threading.Event(), threading.Event()
    first, _ = run_in_thread(lambda: tts.synthesize("First.", "en", None))
    assert fake.inside.wait(5)
    second, box = run_in_thread(lambda: tts.synthesize("Second.", "en", None, cancelled=stop.is_set))
    stop.set()
    second.join(5)
    assert isinstance(box.get("error"), RpcError) and box["error"].code == "cancelled"
    fake.gate.set()
    first.join(5)
    assert [t[1] for t in fake.takes] == ["First."]


@pytest.mark.parametrize("kind, what", [("narration", "another narration"), ("analysis", "Analyze & Clone"),
                                        ("conversion", "the Voice Changer"), ("dub", "Dub")])
def test_a_waiting_synthesis_names_what_holds_the_model_then_holds_it_as_a_narration(fake, kind, what):
    tts._holder[0] = kind  # as the holder of tts._lock names itself
    said, stop = [], threading.Event()
    assert tts._lock.acquire(timeout=5)  # held by a `kind`
    try:
        t, box = run_in_thread(lambda: tts.synthesize("Hi.", "en", None, cancelled=stop.is_set, waiting=said.append))
        t.join(0.5)
        stop.set()
        t.join(5)
    finally:
        tts._lock.release()
    assert said == [f"Waiting for {what} to finish", None] and box["error"].code == "cancelled"
    tts.synthesize("Hi.", "en", None)
    assert tts._holder[0] == "narration"


def test_a_synthesis_for_a_dub_holds_the_model_as_dub(fake):
    tts._holder[0] = "dub"
    said, stop = [], threading.Event()
    assert tts._lock.acquire(timeout=5)  # held by another dub's synthesis
    try:
        t, box = run_in_thread(lambda: tts.synthesize("Hi.", "en", None, cancelled=stop.is_set, waiting=said.append,
                                                      me="dub"))
        t.join(0.5)
        stop.set()
        t.join(5)
    finally:
        tts._lock.release()
    assert said == ["Waiting for another dub to finish", None] and box["error"].code == "cancelled"
    tts._holder[0] = "narration"
    tts.synthesize("Hi.", "en", None, me="dub")
    assert tts._holder[0] == "dub"


def wait_for(cond, seconds=5):
    deadline = time.time() + seconds
    while not cond() and time.time() < deadline:
        time.sleep(0.02)
    return cond()


def take_model(kind, cancelled, waiting):
    """Takes the model as a job of `kind` does: Narrate's synthesis, a conversion's or a design's turn."""
    if kind == "narration":
        tts.synthesize("Hi.", "en", None, cancelled=cancelled, waiting=waiting)
        return
    with {"conversion": changer._turn, "design": design._turn}[kind](cancelled, waiting):
        pass


@pytest.mark.parametrize("kind", ["narration", "conversion", "design"])
def test_a_job_names_itself_the_holder_before_it_says_it_goes_on(fake, kind):
    """One that waits for the model names its holder when it says so: a conversion that had the model but not yet
    its name made an analysis say 'Waiting for another analysis to finish' for the whole conversion."""
    seen = []
    tts._holder[0] = "dub"
    assert tts._lock.acquire(timeout=5)
    try:
        t, box = run_in_thread(lambda: take_model(kind, lambda: False, lambda m: seen.append((m, tts._holder[0]))))
        assert wait_for(lambda: seen)
    finally:
        tts._lock.release()
    t.join(5)
    assert "error" not in box and seen == [("Waiting for Dub to finish", "dub"), (None, kind)]


@pytest.mark.parametrize("kind", ["narration", "conversion", "design"])
def test_a_waiting_job_names_each_job_the_model_passes_to(fake, kind):
    said, stop = [], threading.Event()
    tts._holder[0] = "dub"
    assert tts._lock.acquire(timeout=5)
    try:
        t, box = run_in_thread(lambda: take_model(kind, stop.is_set, said.append))
        assert wait_for(lambda: said)
        tts._holder[0] = "analysis"  # the dub is done; an analysis took the model before this job could
        assert wait_for(lambda: len(said) == 2), said
        stop.set()
        t.join(5)
    finally:
        tts._lock.release()
    assert said == ["Waiting for Dub to finish", "Waiting for Analyze & Clone to finish", None]
    assert box["error"].code == "cancelled"


def test_a_model_loaded_in_one_thread_runs_in_another(monkeypatch):
    """MLX ties an array not computed yet to the thread that made it: another thread that uses it fails with 'There is
    no Stream(gpu, N) in current thread'. The Voice Changer loads Chatterbox in its job's thread and runs S3Gen alone,
    so T3's rope tables (_freqs: no parameter, so the load never computed them) were left to Narrate's thread."""
    import mlx.core as mx
    import mlx.nn as nn

    class Rope(nn.Module):  # as mlx_lm's Llama3RoPE
        def __init__(self):
            super().__init__()
            self._freqs = mx.arange(4) * 2.0

    class Chatterbox:
        kind = "mlx"

        def __init__(self):
            self.model = nn.Sequential(Rope())
    monkeypatch.setattr(tts, "_Mlx", Chatterbox)
    monkeypatch.setattr(tts, "_loaded", None)
    t, loaded = run_in_thread(lambda: tts._backend("mlx"))
    t.join(5)
    t, used = run_in_thread(lambda: (loaded["result"].model.layers[0]._freqs + 1).tolist())
    t.join(5)
    assert used.get("result") == [1.0, 3.0, 5.0, 7.0], used.get("error")


def test_does_not_wait_for_a_transcription(fake):
    assert stt._lock.acquire(timeout=5)
    try:
        assert tts.synthesize("Hello.", "en", None).size
    finally:
        stt._lock.release()


# --- the stock voice -------------------------------------------------------------------

def test_studio_default_asset():
    with wave.open(str(tts.STUDIO_DEFAULT)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (24000, 1, 2)
        assert 8 <= w.getnframes() / 24000 <= 12
    assert tts.STUDIO_DEFAULT.stat().st_size < 1_000_000
    assert (tts.STUDIO_DEFAULT.parent / "README.md").exists()


def test_every_watermark_runs_with_autograd_off(monkeypatch):
    """Perth's weights ask for gradients: with autograd on, marking a 10-minute take kept gigabytes."""
    import torch
    seen = []

    class Marker:
        def apply_watermark(self, y, sample_rate):
            seen.append((sample_rate, torch.is_inference_mode_enabled()))
            return y

    y = np.ones(10, np.float32)
    narration = tts._Mlx.__new__(tts._Mlx)  # a narration piece
    narration.watermarker = Marker()
    narration.model = types.SimpleNamespace(generate=lambda text, **kw: [types.SimpleNamespace(audio=y)])
    narration.generate("Hello.", "en", tts.STUDIO_DEFAULT, 0.5)
    monkeypatch.setattr(tts, "_loaded", narration)  # a conversion marks with the loaded model's watermarker
    changer._mark(y)
    monkeypatch.setattr(dub, "_perth", Marker())  # a dub's take
    dub._mark(y, tts.RATE)
    assert seen == [(tts.RATE, True)] * 3


# --- the real models (opt-in: VS_TEST_MODELS_DIR) ---------------------------------------

EN = "Welcome to the voice studio. Everything you hear was generated on this computer."
SW = "Habari za asubuhi. Leo ni siku nzuri sana. Watoto wako shuleni, na mama yuko sokoni na baba."
SHORT = {"en": "This is one more take.", "sw": "Habari za asubuhi."}


def real_models_dir():
    d = os.environ.get("VS_TEST_MODELS_DIR")
    need = (*TTS_MODELS, "whisper-large-v3-turbo")
    return Path(d) if d and all((Path(d) / m / ".complete").exists() for m in need) else None


@pytest.fixture(scope="module")
def me(tmp_path_factory):
    """A voice as the library keeps it (24 kHz mono 16-bit): me.aiff's words, said by macOS `say`."""
    if real_models_dir() is None or not shutil.which("say"):
        pytest.skip("real-model tests need VS_TEST_MODELS_DIR with the TTS models and Whisper, and macOS `say`")
    d = tmp_path_factory.mktemp("voice")
    subprocess.run(["say", "-o", str(d / "me.aiff"), ENGLISH], check=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(d / "me.aiff"), "-ac", "1", "-ar", "24000",
                    "-c:a", "pcm_s16le", str(d / "me.wav")], check=True)
    yield d / "me.wav"
    tts._unload()  # leave the memory to the tests that follow


@pytest.fixture
def real(me, monkeypatch):
    monkeypatch.setenv("VS_MODELS_DIR", str(real_models_dir()))
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    return me


def save(path, audio):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(tts.RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return path


def error_rate(reference, heard, characters=False):
    """Word error rate (character error rate for Chinese), ignoring case and punctuation."""
    def tokens(text):
        text = "".join(" " if unicodedata.category(c)[0] in "PS" else c for c in unicodedata.normalize("NFKC", text))
        return list(text.replace(" ", "")) if characters else text.lower().split()
    r, h = tokens(reference), tokens(heard)
    d = list(range(len(h) + 1))
    for i, rt in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, ht in enumerate(h, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (rt != ht))
    return d[-1] / len(r)


def rss():
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())])) * 1024


@pytest.mark.model
# the mlx and the torch backend. SW has 17 words, so each misheard word adds 0.06. Nine takes measured 0.06-0.29
# (mean 0.16) and 0.25 failed one of them; 0.35 is the error above which the language sweep calls a language suspect.
@pytest.mark.parametrize("language, text, limit", [("en", EN, 0.25), ("sw", SW, 0.35)])
def test_real_cloned_voice_is_understood(real, tmp_path, language, text, limit):
    heard = stt.transcribe(save(tmp_path / "take.wav", tts.synthesize(text, language, real)), language)["text"]
    assert error_rate(text, heard) <= limit, heard


@pytest.mark.model
def test_real_switching_backends_frees_the_other(real, capsys):
    import mlx.core as mx
    tts._unload()
    base, sizes = mx.get_active_memory(), []
    tts.synthesize(SHORT["en"], "en", real)
    mlx_model, sizes = weakref.ref(tts._loaded.model), sizes + [("en", rss(), mx.get_active_memory())]
    assert mx.get_active_memory() > base + 2e9  # the MLX weights
    tts.synthesize(SHORT["sw"], "sw", real)
    torch_model, sizes = weakref.ref(tts._loaded.model), sizes + [("sw", rss(), mx.get_active_memory())]
    assert mlx_model() is None and mx.get_active_memory() < base + 1e8
    tts.synthesize(SHORT["en"], "en", real)
    sizes.append(("en", rss(), mx.get_active_memory()))
    assert torch_model() is None
    with capsys.disabled():
        print("\nAfter each switch, process RSS / MLX memory:", ", ".join(f"{l} {r / 1e9:.2f} / {a / 1e9:.2f} GB"
                                                                         for l, r, a in sizes))


def differ(a, b):
    """Another take, not the same one: the same take can come back with float noise (seen: 1.2e-7)."""
    return len(a) != len(b) or np.abs(a - b).max() > 0.01


@pytest.mark.model
def test_real_takes_differ_also_after_a_switch(real):
    # Regenerate must give a new take: mlx-audio's S3Gen seeds MLX's generator with 0 whenever it loads
    tts._unload()
    en1, en2, sw1, sw2, en3, sw3 = (tts.synthesize(SHORT[l], l, real) for l in ("en", "en", "sw", "sw", "en", "sw"))
    assert differ(en1, en2) and differ(sw1, sw2)
    assert differ(en3, en1) and differ(sw3, sw1)  # the first take after a reload


FIRST_TAKES = """
import json, sys
import numpy as np
from voicestudio_engine import tts
for language, text in json.loads(sys.argv[2]).items():
    np.save(f"{sys.argv[1]}/{language}.npy", tts.synthesize(text, language, None))
"""


@pytest.mark.model
def test_real_first_take_differs_between_processes(real, tmp_path):
    # a restart must not replay the first take: MLX seeds 0 on load (torch's CPU generator starts from a random seed)
    tts._unload()  # one TTS model in memory on this Mac: the child's
    for run in "ab":
        (tmp_path / run).mkdir()
        subprocess.run([sys.executable, "-c", FIRST_TAKES, str(tmp_path / run), json.dumps(SHORT)], check=True,
                       env=dict(os.environ, HF_HUB_OFFLINE="1"), capture_output=True)
    assert [l for l in SHORT if not differ(*(np.load(tmp_path / run / f"{l}.npy") for run in "ab"))] == []


@pytest.mark.model
@pytest.mark.parametrize("language", ["en", "sw"])
def test_real_every_take_carries_the_watermark(real, language):
    import perth
    audio = tts.synthesize(EN if language == "en" else SW, language, real)
    assert np.mean(perth.PerthImplicitWatermarker().get_watermark(audio, sample_rate=tts.RATE)) > 0.9


LONG_ZH = ("春天来了，公园里的花都开了。孩子们在草地上奔跑，老人们坐在长椅上聊天。湖面上有几只白色的天鹅，它们慢慢地游来游去。"
           "远处的山上还有一些积雪，在阳光下闪闪发光。我们沿着小路一直走到湖的另一边，那里有一家小小的茶馆。"
           "茶馆的老板非常热情，给我们泡了一壶绿茶。我们一边喝茶，一边看着窗外的风景，感觉非常放松。"
           "下午的时候，天空突然变得阴沉，好像要下雨了。我们赶紧收拾东西，准备回家。在回家的路上，我们看到了一道美丽的彩虹，"
           "大家都非常高兴。这真是一个难忘的周末，我们约定下个月再来这里看看。")


@pytest.mark.model
def test_real_a_long_chinese_paragraph_is_understood(real, tmp_path):
    # as one take these 238 characters came back garbled (character error 0.65: phrases dropped, repeated, made up)
    assert len(LONG_ZH) == 238
    heard = stt.transcribe(save(tmp_path / "zh.wav", tts.synthesize(LONG_ZH, "zh", None)), "zh")["text"]
    assert error_rate(LONG_ZH, heard, characters=True) <= 0.15, heard


OFFLINE = {"en": EN, "sw": SW, "zh": "今天天气很好，所以我们去公园散步。"}
GENERATE = """
import json, sys, wave
import numpy as np
from voicestudio_engine import tts
for language, text in json.loads(sys.argv[2]).items():
    audio = tts.synthesize(text, language, None)
    with wave.open(f"{sys.argv[1]}/{language}.wav", "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(tts.RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
"""


@pytest.mark.model
def test_real_works_with_the_network_blocked(real, tmp_path):
    tts._unload()
    home = tmp_path / "home"  # nothing to reuse: no ~/.pkuseg, no Hugging Face cache
    home.mkdir()
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ("NO_PROXY", "HF_HOME", "HF_HUB_CACHE", "XDG_CACHE_HOME", "PKUSEG_HOME")}
    env.update({k: "http://127.0.0.1:9" for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                                                  "http_proxy", "https_proxy", "all_proxy")})
    env.update(HOME=str(home), HF_HUB_OFFLINE="1")
    r = subprocess.run([sys.executable, "-c", GENERATE, str(tmp_path), json.dumps(OFFLINE)], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-3000:]
    assert "Cangjie" not in r.stderr and "pkuseg" not in r.stderr  # no "Could not load Cangjie mapping"
    assert not (home / ".pkuseg").exists()
    assert [p for p in home.rglob("*") if "huggingface" in str(p).lower()] == []
    for language, text in OFFLINE.items():
        heard = stt.transcribe(tmp_path / f"{language}.wav", language)["text"]
        assert error_rate(text, heard, characters=language == "zh") <= 0.25, (language, heard)
