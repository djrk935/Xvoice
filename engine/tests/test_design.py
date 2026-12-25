import json, os, re, threading, types, uuid, wave
from pathlib import Path
import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from voicestudio_engine import analyze, design, models, rpc, server, tts
from voicestudio_engine.rpc import RpcError
from test_analyze import syllables, wait_for
from test_server import BASE, PORT, web  # noqa: F401 (fixtures)
from test_tts import FakeBackend, FakeMlx

R24 = 24000
QWEN, VOX = tts.DESIGN["qwen-design"], tts.DESIGN["voxcpm"]
QWEN_LANGUAGES = {"zh", "en", "ja", "ko", "de", "fr", "ru", "pt", "es", "it"}


def talk(seconds, rate=R24, value=0.05):
    """Speech to the gate: 2.5 s runs of buzzy syllables from 0.5 s, every 3 s (0.5 s pauses to cut in), quiet."""
    x = np.zeros(int(seconds * rate), np.float32)
    for s in np.arange(0.5, seconds - 2.5, 3.0):
        x[int(s * rate):int(s * rate) + int(2.5 * rate)] = syllables(2.5, 150, rate, value)
    return x


class Fakes:
    """The design models, faked: a take is `seconds(text)` of talk at the model's rate (Qwen 24 kHz, VoxCPM2 48 kHz);
    `gate` holds take `hold_at`. takes: (kind, text, instruction, language) each; seeds: every mx.random.seed."""

    def __init__(self):
        self.takes, self.seeds, self.seconds = [], [], lambda text: 15.0
        self.gate, self.hold_at, self.inside = None, 1, threading.Event()


def fake_design(fakes, kind, rate):
    class Fake(FakeBackend):
        def generate(self, text, instruct, language):
            k = len(fakes.takes)
            fakes.takes.append((self.kind, text, instruct, language))
            if fakes.gate and k == fakes.hold_at:
                fakes.inside.set()
                assert fakes.gate.wait(10)
            return talk(fakes.seconds(text), rate), rate
    Fake.kind = kind
    return Fake


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    d = types.SimpleNamespace(**{k: tmp_path / k for k in ("renders", "voices", "trash", "models")}, tmp=tmp_path)
    for k in ("renders", "voices", "trash", "models"):
        monkeypatch.setenv(f"VS_{k.upper()}_DIR", str(getattr(d, k)))
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    for m in (QWEN, VOX, tts.MLX, tts.TOKENIZER):
        (d.models / m).mkdir(parents=True)
        (d.models / m / ".complete").touch()
    d.voices.mkdir()
    d.renders.mkdir()
    return d


@pytest.fixture
def seeds(monkeypatch):
    import mlx.core as mx
    found = []
    monkeypatch.setattr(mx.random, "seed", found.append)
    return found


@pytest.fixture
def fakes(dirs, seeds, monkeypatch):
    f = Fakes()
    f.seeds = seeds
    monkeypatch.setattr(tts, "_QwenDesign", fake_design(f, "qwen-design", 24000))
    monkeypatch.setattr(tts, "_VoxCpm", fake_design(f, "voxcpm", 48000))
    monkeypatch.setattr(tts, "_Mlx", FakeMlx)
    FakeBackend.loads, FakeBackend.takes, FakeBackend.gate = [], [], None
    yield f
    if f.gate:
        f.gate.set()
    for did in list(design._jobs._live):  # no job outlives its test
        design._jobs._live[did].set()
    assert wait_for(lambda: not design._jobs._live, 10)
    tts._unload()


def call(method, **params):
    out = []
    rpc.handle({"id": "1", "method": method, "params": params}, send=out.append)
    return out[-1]


def result(method, **params):
    r = call(method, **params)
    assert "result" in r, r
    return r["result"]


def create(**params):
    return result("design.create", **({"description": "A warm, calm voice.", "language": "en"} | params))["id"]


def finished(did, seconds=60):
    assert wait_for(lambda: result("design.get", id=did)["status"] not in ("queued", "running"), seconds)
    return result("design.get", id=did)


def folder_of(dirs, did):
    return dirs.renders / "designs" / did


def designs(dirs):
    d = dirs.renders / "designs"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


# --- the description -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("params, instruction", [
    ({"description": "  Warm and calm, British.  "}, "Warm and calm, British."),
    ({"description": "Warm and calm", "gender": "female", "age": "older", "pitch": "low", "pace": "slow"},
     "Warm and calm. A female voice, older, low-pitched, speaking slowly."),
    ({"gender": "male"}, "A male voice."),
    ({"age": "young", "pace": "fast"}, "A voice, young, speaking quickly."),
    ({"age": "adult", "pitch": "medium", "pace": "normal"},
     "A voice, adult, medium-pitched, speaking at a normal pace."),
    ({"description": "Bright!", "pitch": "high", "gender": "Any"}, "Bright! A voice, high-pitched."),
    ({"description": "温暖的声音。", "gender": "female"}, "温暖的声音。 A female voice."),
    ({"description": "Husky", "gender": None, "age": "", "pitch": "any", "pace": "Any"}, "Husky")])
def test_the_instruction_is_the_text_then_the_choices_as_words(params, instruction):
    assert design.describe(params)[2] == instruction


def test_describe_gives_the_trimmed_text_and_only_the_choices_made():
    assert design.describe({"description": " Husky ", "gender": "male", "age": "Any"})[:2] == ("Husky",
                                                                                                {"gender": "male"})


@pytest.mark.parametrize("params, code", [
    ({}, "description_required"), ({"description": "   "}, "description_required"),
    ({"description": None, "gender": "Any", "age": "any"}, "description_required"),
    ({"description": 3}, "description_required"),
    ({"description": "x" * 501}, "description_too_long"),
    ({"description": "x", "gender": "other"}, "bad_params"), ({"description": "x", "age": "old"}, "bad_params"),
    ({"pace": True}, "bad_params"), ({"pitch": ["low"]}, "bad_params"), ({"gender": "Female"}, "bad_params")])
def test_a_description_needs_text_or_a_choice_and_known_choices(params, code):
    with pytest.raises(RpcError) as e:
        design.describe(params)
    assert e.value.code == code


def test_500_characters_after_trimming_are_allowed():
    assert design.describe({"description": " " + "x" * 500 + "\n"})[2] == "x" * 500


@pytest.mark.parametrize("params, code", [
    ({"description": ""}, "description_required"), ({"description": "x" * 501}, "description_too_long"),
    ({"language": None}, "bad_language"), ({"language": "xx"}, "bad_language"), ({"language": "EN"}, "bad_language"),
    ({"language": ["en"]}, "bad_language"), ({"gender": "robot"}, "bad_params")])
def test_create_checks_its_params_before_anything_is_made(dirs, fakes, params, code):
    r = call("design.create", **({"description": "Warm.", "language": "en"} | params))
    assert r["error"]["code"] == code and designs(dirs) == [] and fakes.takes == []


@pytest.mark.parametrize("model, language, other", [(QWEN, "en", "nl"), (VOX, "nl", "en")])
def test_model_missing_names_the_model_the_language_routes_to(dirs, fakes, model, language, other):
    (dirs.models / model / ".complete").unlink()
    r = call("design.create", description="Warm.", language=language)
    assert r["error"]["code"] == "model_missing" and models.MANIFEST[model].name in r["error"]["message"]
    assert designs(dirs) == []
    assert finished(create(language=other))["status"] == "done"


# --- routing and passages --------------------------------------------------------------------------------------

def test_routing_covers_exactly_the_chatterbox_languages():
    assert set(design.ROUTING) == set(tts.LANGUAGES)
    assert {c for c, kind in design.ROUTING.items() if kind == "qwen-design"} == QWEN_LANGUAGES
    assert {kind for c, kind in design.ROUTING.items() if c not in QWEN_LANGUAGES} == {"voxcpm"}
    assert set(tts.DESIGN) == set(design.ROUTING.values()) and set(tts.DESIGN.values()) <= set(models.MANIFEST)


def test_qwen_gets_each_language_by_a_name_it_knows():
    # the codec language ids in the Qwen3-TTS VoiceDesign config.json
    known = {"chinese", "english", "german", "italian", "portuguese", "spanish", "japanese", "korean", "french",
             "russian"}
    assert {tts.LANGUAGES[c].lower() for c in QWEN_LANGUAGES} == known


@pytest.mark.parametrize("language", sorted(tts.LANGUAGES))
def test_every_language_has_its_own_passage_of_two_or_three_sentences(language):
    passage = design.PASSAGES[language]
    assert 2 <= len(re.findall(r"[.!?。！？।]", passage)) <= 3, passage
    assert 140 <= tts._size(passage) <= 300 and not re.search(r"\d", passage)
    assert language == "en" or passage != design.PASSAGES["en"]


def test_passages_cover_exactly_the_chatterbox_languages():
    assert set(design.PASSAGES) == set(tts.LANGUAGES)


def test_the_japanese_passage_spells_the_words_qwen_misread_in_kana():
    # Qwen read 止んだ as 死んだ ("died"), とんだ and more, and 小雨 as しょうあめ; 立ち止まって it read right
    p = design.PASSAGES["ja"]
    assert "止んだ" not in p and "小雨" not in p and "やんだ" in p and "こさめ" in p


def test_the_danish_passage_is_long_enough_for_voxcpm2():
    # VoxCPM2 reads Danish at 19-22 characters a second: 214 of them took 9.8-11.2 s, and one take was read twice
    assert tts._size(design.PASSAGES["da"]) >= 260


# --- the backends ----------------------------------------------------------------------------------------------

class Recorder:
    """An mlx-audio model: records its call, gives back two parts."""
    sample_rate = 48000

    def __init__(self):
        self.kwargs = None

    def generate(self, **kwargs):
        self.kwargs = kwargs
        return iter([types.SimpleNamespace(audio=np.ones(4, np.float32)), types.SimpleNamespace(audio=np.ones((1, 2)))])

    generate_voice_design = generate


def test_the_backends_call_the_models_as_mlx_audio_expects():
    vox = object.__new__(tts._VoxCpm)
    vox.model = Recorder()
    y, rate = vox.generate("Hei.", "warm (a bit raspy), calm（soft）", "fi")
    assert vox.model.kwargs == {"text": "Hei.", "instruct": "warm a bit raspy , calm soft", "inference_timesteps": 10,
                                "cfg_value": 2.0, "max_tokens": 200}  # 32 s
    assert y.dtype == np.float32 and (len(y), rate) == (6, 48000)
    qwen = object.__new__(tts._QwenDesign)
    qwen.model = Recorder()
    qwen.generate("Hallo.", "warm (raspy)", "de")
    assert qwen.model.kwargs == {"text": "Hallo.", "instruct": "warm (raspy)", "language": "German", "max_tokens": 400}


def test_a_take_stops_just_past_the_30_s_a_candidate_keeps():
    # VoxCPM2 decodes a whole take at once: a 60 s runaway needed over 13 GB
    assert design.MAX_S < tts.DESIGN_MAX_S <= design.MAX_S + 5


@pytest.mark.parametrize("cls, model", [("_QwenDesign", QWEN), ("_VoxCpm", VOX)])
def test_a_design_model_loads_from_the_models_folder_never_the_hub(dirs, monkeypatch, cls, model):
    import mlx_audio.utils
    from mlx_audio.tts import utils
    seen = []
    monkeypatch.setattr(utils, "load_model", lambda path: seen.append((path, mlx_audio.utils.snapshot_download)))
    getattr(tts, cls)()
    assert seen == [(dirs.models / model, tts._refuse)]


# --- one candidate: the length rule and levelling --------------------------------------------------------------

class Takes:
    """A model that gives back `takes` ((audio, rate) each) in turn; `texts` = what it was asked to read."""

    def __init__(self, *takes):
        self.takes, self.texts = list(takes), []

    def generate(self, text, instruct, language):
        self.texts.append(text)
        return self.takes.pop(0)


def test_a_candidate_is_the_passage_at_24_khz_levelled_to_minus_27_lufs(seeds):
    model = Takes((talk(15), R24))
    y = design._candidate(model, "Warm.", "en", 7)
    assert y.dtype == np.float32 and len(y) == 15 * R24 and seeds == [7]
    assert model.texts == [design.PASSAGES["en"]] and analyze._lufs(y, R24) == pytest.approx(-27, abs=0.2)


def test_a_48_khz_take_comes_back_at_24_khz(seeds):
    y = design._candidate(Takes((talk(15, 48000), 48000)), "Warm.", "sw", 7)
    assert abs(len(y) - 15 * R24) <= 2


def test_under_10_s_it_reads_the_passage_twice_once_with_the_same_seed(seeds):
    model = Takes((talk(6), R24), (talk(20), R24))
    y = design._candidate(model, "Warm.", "en", 7)
    p = design.PASSAGES["en"]
    assert model.texts == [p, f"{p} {p}"] and seeds == [7, 7] and len(y) == 20 * R24


def test_still_under_10_s_it_keeps_the_second_take(seeds):
    model = Takes((talk(6), R24), (talk(8), R24))
    assert len(design._candidate(model, "Warm.", "en", 7)) == 8 * R24 and len(model.texts) == 2


def test_over_30_s_it_is_cut_in_the_middle_of_the_last_pause_before_30_s(seeds):
    y = design._candidate(Takes((talk(36), R24)), "Warm.", "en", 7)
    assert len(y) / R24 == pytest.approx(27.25, abs=0.1)  # pauses at 3.0-3.5 s, 6.0-6.5 s ... 30.0-30.5 s
    assert analyze._lufs(y, R24) == pytest.approx(-27, abs=0.2)


def test_over_30_s_with_no_pause_it_is_cut_at_30_s_faded_out(seeds):
    y = design._candidate(Takes((syllables(36, 150, R24, 0.05), R24)), "Warm.", "en", 7)
    assert len(y) == 30 * R24 and y[-1] == 0


# --- the job ---------------------------------------------------------------------------------------------------

def test_a_design_is_three_levelled_candidates_from_seeds_base_plus_1_to_3(dirs, fakes):
    did = create(description="Warm and calm", gender="female")
    d = finished(did)
    assert d["status"] == "done", d
    assert {k: d[k] for k in ("progress", "waiting", "language", "model", "instruction", "description", "gender",
                              "age", "pitch", "pace")} == {
        "progress": 1.0, "waiting": None, "language": "en", "model": QWEN,
        "instruction": "Warm and calm. A female voice.", "description": "Warm and calm", "gender": "female",
        "age": None, "pitch": None, "pace": None}
    assert d["candidates"] == [{"n": n, "duration_s": 15.0} for n in (1, 2, 3)] and d["created_at"].endswith("Z")
    base = int(did[:8], 16)
    assert fakes.seeds == [base + 1, base + 2, base + 3]
    assert fakes.takes == [("qwen-design", design.PASSAGES["en"], "Warm and calm. A female voice.", "en")] * 3
    assert sorted(p.name for p in folder_of(dirs, did).iterdir()) == [
        "candidate-1.wav", "candidate-2.wav", "candidate-3.wav", "job.json"]
    for n in (1, 2, 3):
        with wave.open(str(folder_of(dirs, did) / f"candidate-{n}.wav")) as w:
            assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) == (R24, 1, 2, 15 * R24)
        y = sf.read(str(folder_of(dirs, did) / f"candidate-{n}.wav"), dtype="float32")[0]
        assert analyze._lufs(y, R24) == pytest.approx(-27, abs=0.2)


def test_another_job_is_other_seeds(dirs, fakes):
    first, second = create(), create()
    assert finished(first)["status"] == finished(second)["status"] == "done"
    assert sorted(fakes.seeds) == sorted(int(d[:8], 16) + n for d in (first, second) for n in (1, 2, 3))


def test_a_voxcpm_language_goes_to_voxcpm2_and_comes_back_at_24_khz(dirs, fakes):
    did = create(language="sw")
    d = finished(did)
    assert (d["status"], d["model"]) == ("done", VOX) and {t[0] for t in fakes.takes} == {"voxcpm"}
    assert fakes.takes[0][1] == design.PASSAGES["sw"]
    with wave.open(str(folder_of(dirs, did) / "candidate-1.wav")) as w:
        assert w.getframerate() == R24 and abs(w.getnframes() - 15 * R24) <= 2


def test_a_short_take_is_read_again_in_the_job(dirs, fakes):
    fakes.seconds = lambda text: 20.0 if len(text) > len(design.PASSAGES["en"]) else 6.0
    did = create()
    d = finished(did)
    base = int(did[:8], 16)
    assert d["candidates"] == [{"n": n, "duration_s": 20.0} for n in (1, 2, 3)]
    assert fakes.seeds == [base + 1, base + 1, base + 2, base + 2, base + 3, base + 3]


def test_candidates_appear_one_by_one(dirs, fakes):
    fakes.gate = threading.Event()
    did = create()
    assert fakes.inside.wait(10)
    d = result("design.get", id=did)
    assert (d["status"], d["candidates"], d["progress"]) == ("running", [{"n": 1, "duration_s": 15.0}], 0.3333)
    assert (folder_of(dirs, did) / "candidate-1.wav").is_file()
    assert not (folder_of(dirs, did) / "candidate-2.wav").exists()
    fakes.gate.set()
    assert [c["n"] for c in finished(did)["candidates"]] == [1, 2, 3]


def test_cancel_stops_the_job_before_the_next_candidate(dirs, fakes):
    fakes.gate = threading.Event()
    did = create()
    assert fakes.inside.wait(10)
    result("design.cancel", id=did)
    fakes.gate.set()
    d = finished(did, 5)
    assert d["status"] == "cancelled" and "error" not in d and len(fakes.takes) == 2
    assert [c["n"] for c in d["candidates"]] == [1, 2] and not (folder_of(dirs, did) / "candidate-3.wav").exists()


def test_delete_of_a_running_design_stops_it_then_trashes_it(dirs, fakes):
    fakes.gate = threading.Event()
    did = create()
    assert fakes.inside.wait(10)
    result("design.delete", id=did)
    fakes.gate.set()
    assert wait_for(lambda: not design._jobs._live, 5)
    assert not folder_of(dirs, did).exists() and [p.name for p in dirs.trash.iterdir()] == [f"design-{did}"]


def test_delete_of_a_finished_design_trashes_it(dirs, fakes):
    did = create()
    assert finished(did)["status"] == "done"
    assert result("design.delete", id=did) == {}
    assert designs(dirs) == [] and [p.name for p in dirs.trash.iterdir()] == [f"design-{did}"]
    assert call("design.get", id=did)["error"]["code"] == "not_found"


def test_a_model_that_fails_ends_the_job_with_an_error(dirs, fakes):
    def boom(text):
        raise RuntimeError("out of memory")
    fakes.seconds = boom
    d = finished(create())
    assert (d["status"], d["error"]) == ("error", {"code": "internal", "message": "out of memory"})


def test_a_design_the_server_stopped_reads_as_interrupted_and_keeps_its_candidates(dirs):
    folder = design.new_folder()
    (folder / "job.json").write_text(json.dumps({"id": folder.name, "created_at": "2026-12-23T00:00:00Z",
                                                 "status": "running", "candidates": [{"n": 1, "duration_s": 15.0}]}))
    d = result("design.get", id=folder.name)
    assert (d["status"], d["error"]) == ("error", {"code": "interrupted", "message": (
        "Voice Studio was closed while this ran. Generate again.")})
    assert d["candidates"] == [{"n": 1, "duration_s": 15.0}]


def test_server_start_trashes_folders_without_a_state_and_clears_half_written_candidates(dirs):
    empty, stopped = design.new_folder(), design.new_folder()
    (stopped / "job.json").write_text(json.dumps({"id": stopped.name, "status": "running"}))
    for name in ("candidate-1.wav", "candidate-2.tmp.wav"):
        (stopped / name).write_bytes(b"x")
    design.trash_old()
    assert [p.name for p in dirs.trash.iterdir()] == [f"design-{empty.name}"]
    assert sorted(p.name for p in stopped.iterdir()) == ["candidate-1.wav", "job.json"]


@pytest.mark.parametrize("bad", ["../x", "nope", str(uuid.uuid4()), str(uuid.uuid4()).upper(), None, 3])
def test_unknown_or_malformed_ids_are_not_found(dirs, bad):
    for method in ("design.get", "design.cancel", "design.delete", "design.save"):
        assert call(method, id=bad, n=1, name="V")["error"]["code"] == "not_found"


def test_the_rpc_methods_are_registered():
    assert {"design.create", "design.get", "design.cancel", "design.delete", "design.save"} <= set(rpc.HANDLERS)


def test_the_stdio_engine_serves_design(engine):
    r, _ = engine.call(1, "design.get", {"id": "nope"})
    assert r["error"]["code"] == "not_found"


# --- waiting for the model --------------------------------------------------------------------------------------

def test_a_design_waits_for_narrate_says_so_and_can_be_cancelled(dirs, fakes):
    tts._holder[0] = "narration"  # as the holder of tts._lock names itself
    assert tts._lock.acquire(timeout=5)
    try:
        did = create()
        assert wait_for(lambda: result("design.get", id=did)["waiting"] == "Waiting for Narrate to finish", 10)
        result("design.cancel", id=did)
        d = finished(did, 5)
        assert (d["status"], d["waiting"], fakes.takes) == ("cancelled", None, [])
    finally:
        tts._lock.release()


def test_a_second_design_waits_for_the_first(dirs, fakes):
    fakes.gate, fakes.hold_at = threading.Event(), 0
    first = create()
    assert fakes.inside.wait(10)
    second = create()
    assert wait_for(lambda: result("design.get", id=second)["waiting"] == "Waiting for another design to finish", 10)
    fakes.gate.set()
    assert finished(first)["status"] == finished(second)["status"] == "done"
    assert result("design.get", id=second)["waiting"] is None


def test_while_a_design_runs_narrate_and_analysis_stages_wait_saying_so(dirs, fakes, monkeypatch):
    monkeypatch.setattr(analyze, "_free_whisper", lambda: None)
    fakes.gate = threading.Event()
    did = create()
    assert fakes.inside.wait(10)
    said, stop, codes = [], threading.Event(), []

    def run(fn):
        def target():
            try:
                fn()
            except RpcError as e:
                codes.append(e.code)
        t = threading.Thread(target=target)
        t.start()
        return t

    def stage():
        with analyze._alone(stop.is_set, said.append):
            pass
    waiters = [run(lambda: tts.synthesize("Hello.", "en", None, cancelled=stop.is_set, waiting=said.append)),
               run(stage)]
    assert wait_for(lambda: said.count("Waiting for Design to finish") == 2, 5), said
    stop.set()
    for t in waiters:
        t.join(5)
    assert codes == ["cancelled", "cancelled"]
    fakes.gate.set()
    assert finished(did)["status"] == "done"


def test_narrate_after_a_design_unloads_the_design_model(dirs, fakes):
    assert finished(create())["status"] == "done"
    assert tts.synthesize("Hello.", "en", None).size  # FakeMlx refuses to load beside another model
    assert FakeBackend.loads == ["qwen-design", "mlx"]


# --- saving a candidate ------------------------------------------------------------------------------------------

def test_save_makes_a_designed_voice_that_records_how_it_was_made(dirs, fakes):
    did = create(description="Warm and calm", pace="slow")
    assert finished(did)["status"] == "done"
    voice = result("design.save", id=did, n=2, name="  Warm  ")
    assert (voice["name"], voice["source"], voice["languages"], voice["duration_s"]) == ("Warm", "designed", ["en"],
                                                                                        15.0)
    assert voice["consent"] == {"kind": "designed", "description": "Warm and calm. A voice, speaking slowly.",
                                "model": QWEN, "date": voice["consent"]["date"]}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", voice["consent"]["date"])
    assert result("library.list") == [voice]
    with wave.open(str(dirs.voices / voice["id"] / "reference.wav")) as w:
        assert (w.getframerate(), w.getnframes()) == (R24, 15 * R24)


def test_save_keeps_the_languages_given_once_each(dirs, fakes):
    did = create(language="sw")
    assert finished(did)["status"] == "done"
    voice = result("design.save", id=did, n=1, name="Amani", languages=["sw", "en", "sw"])
    assert voice["languages"] == ["sw", "en"] and voice["consent"]["model"] == VOX


@pytest.mark.parametrize("params, code", [
    ({"n": 0}, "not_found"), ({"n": 4}, "not_found"), ({"n": "x"}, "not_found"), ({"n": True}, "not_found"),
    ({"n": None}, "not_found"), ({"n": 1.5}, "not_found"), ({"languages": ["xx"]}, "bad_language"),
    ({"languages": "en"}, "bad_language"), ({"languages": [1]}, "bad_language"), ({"name": ""}, "empty_name"),
    ({"name": None}, "empty_name")])
def test_save_checks_its_params(dirs, fakes, params, code):
    did = create()
    assert finished(did)["status"] == "done"
    assert call("design.save", **({"id": did, "n": 1, "name": "V"} | params))["error"]["code"] == code
    assert result("library.list") == []


def test_a_written_candidate_can_be_saved_while_the_rest_are_generated(dirs, fakes):
    fakes.gate = threading.Event()
    did = create()
    assert fakes.inside.wait(10)
    assert call("design.save", id=did, n=2, name="V")["error"]["code"] == "not_found"
    assert result("design.save", id=did, n=1, name="V")["source"] == "designed"
    fakes.gate.set()
    assert finished(did)["status"] == "done"


# --- the HTTP route ----------------------------------------------------------------------------------------------

@pytest.fixture
def client(web, dirs):
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        yield c


def test_a_candidate_is_served_once_written(client, dirs, fakes):
    fakes.gate = threading.Event()
    did = create()
    assert fakes.inside.wait(10)
    r = client.get(f"/api/design/{did}/candidate/1.wav")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content == (folder_of(dirs, did) / "candidate-1.wav").read_bytes()
    assert client.get(f"/api/design/{did}/candidate/2.wav").status_code == 404
    fakes.gate.set()
    assert finished(did)["status"] == "done"
    assert client.get(f"/api/design/{did}/candidate/3.wav").status_code == 200


@pytest.mark.parametrize("path", ["/api/design/{ID}/candidate/0.wav", "/api/design/{ID}/candidate/4.wav",
                                  "/api/design/{ID}/candidate/x.wav", "/api/design/{ID}/candidate/01.wav",
                                  "/api/design/{UPPER}/candidate/1.wav", "/api/design/not-a-uuid/candidate/1.wav",
                                  "/api/design/..%2F..%2Fetc/candidate/1.wav",
                                  f"/api/design/{uuid.uuid4()}/candidate/1.wav"])
def test_the_route_404s_for_bad_ids_and_numbers(client, dirs, fakes, path):
    did = create()
    assert finished(did)["status"] == "done"
    assert client.get(path.replace("{ID}", did).replace("{UPPER}", did.upper())).status_code == 404


def test_main_trashes_old_designs(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(design, "trash_old", lambda: called.append(1))
    monkeypatch.setattr(server.uvicorn, "Server", lambda config: types.SimpleNamespace(run=lambda: None,
                                                                                         started=True))
    for k, v in (("VS_MODELS_DIR", "m"), ("VS_VOICES_DIR", "v"), ("VS_RENDERS_DIR", "r"), ("VS_TRASH_DIR", "trash")):
        monkeypatch.setenv(k, str(tmp_path / v))
    monkeypatch.setenv("VS_NO_BROWSER", "1")
    monkeypatch.setenv("HF_HUB_OFFLINE", os.environ.get("HF_HUB_OFFLINE", "0"))
    server.main()
    assert called == [1]


# --- the real models (opt-in: VS_TEST_MODELS_DIR) ----------------------------------------------------------------

SENTENCE = {"en": "This voice was designed from a few words, and now it reads anything you give it.",
            "nl": "Deze stem is ontworpen uit een paar woorden, en nu leest hij alles voor wat je hem geeft."}


@pytest.fixture
def real(tmp_path, monkeypatch):
    d = os.environ.get("VS_TEST_MODELS_DIR")
    need = (QWEN, VOX, tts.MLX, tts.TOKENIZER)
    if not d or not all((Path(d) / m / ".complete").exists() for m in need):
        pytest.skip("set VS_TEST_MODELS_DIR to a models dir with both design models and Chatterbox (MLX)")
    monkeypatch.setenv("VS_MODELS_DIR", d)  # read only
    monkeypatch.delenv("VS_FFMPEG", raising=False)
    for k in ("renders", "voices", "trash"):
        (tmp_path / k).mkdir()
        monkeypatch.setenv(f"VS_{k.upper()}_DIR", str(tmp_path / k))
    yield types.SimpleNamespace(renders=tmp_path / "renders")
    tts._unload()


@pytest.mark.model
@pytest.mark.parametrize("language, model", [("en", QWEN), ("nl", VOX)], ids=["qwen", "voxcpm2"])
def test_real_three_candidates_of_10_to_30_s_and_a_saved_one_narrates(real, language, model):
    did = result("design.create", description="A warm, calm voice with a slight rasp.", gender="female", age="older",
                 language=language)["id"]
    d = finished(did, 900)
    assert (d["status"], d["model"], [c["n"] for c in d["candidates"]]) == ("done", model, [1, 2, 3]), d
    for n in (1, 2, 3):
        y, rate = sf.read(str(real.renders / "designs" / did / f"candidate-{n}.wav"), dtype="float32")
        assert rate == R24 and np.isfinite(y).all() and 10 <= len(y) / rate <= 30 and np.abs(y).max() > 0.01
        assert analyze._lufs(y, R24) == pytest.approx(-27, abs=1)
    voice = result("design.save", id=did, n=1, name="Designed")
    assert (voice["source"], voice["languages"], voice["consent"]["model"]) == ("designed", [language], model)
    narration = result("narrate.create", text=SENTENCE[language], language=language, voice_id=voice["id"])
    assert [p["status"] for p in narration["paragraphs"]] == ["done"]
    assert narration["paragraphs"][0]["duration_s"] > 2
