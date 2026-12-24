import os, types, weakref
from pathlib import Path
import pytest
import torch

from voicestudio_engine import models, translate
from voicestudio_engine.rpc import RpcError

FILES = {"config.json", "generation_config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json",
         "special_tokens_map.json", "chat_template.jinja", "LICENSE.txt"}


def test_the_manifest_pins_the_translator():
    spec = models.MANIFEST[models.TRANSLATOR]
    assert models.TRANSLATOR == translate.MODEL == "hy-mt3-1.8b"
    assert (spec.name, spec.repo, spec.revision, spec.feature, spec.approx_bytes, spec.license) == (
        "Translator (Hy-MT3 1.8B)", "tencent/Hy-MT3-1.8B", "3e6f986e50bc409f31168973183bf653b236174d", "translate",
        3_591_907_542, "apache-2.0")
    assert len(spec.allow_patterns) == 8 and set(spec.allow_patterns) == FILES and spec.extras == ()


def test_prompt_with_context_is_the_background_template():
    assert translate.prompt("Hello there.", "es", "Hi. Bye.") == (
        "[Background Information]\nHi. Bye.\nPlease translate the following text into Spanish, taking the provided "
        "background information into consideration.\n[Source Text]\nHello there.")


def test_prompt_without_context_is_the_plain_template():
    plain = ("Translate the following text into Spanish. Note that you should only output the translated result "
             "without any additional explanation:\n\nHello there.")
    assert translate.prompt("Hello there.", "es") == translate.prompt("Hello there.", "es", " \n") == plain


def test_norwegian_is_named_norwegian():
    assert translate.prompt("Good morning.", "no").startswith("Translate the following text into Norwegian. ")


class Ids(dict):
    """What the tokenizer's chat template returns with return_dict=True: tensors by name, movable to a device."""

    def to(self, device):
        self.device = device
        return self


class Tokenizer:
    def __init__(self):
        self.calls = []

    def apply_chat_template(self, messages, **kw):
        self.calls.append((messages, kw))
        return Ids(input_ids=torch.tensor([[1, 2, 3]]), attention_mask=torch.ones(1, 3, dtype=torch.long))

    def decode(self, tokens, skip_special_tokens=False):
        assert skip_special_tokens
        return " " + " ".join(f"t{int(t)}" for t in tokens) + "\n"


EOS = 9


class Model:
    """A forward pass that scores `script`'s tokens in turn (the highest logit), then EOS; logits are [1, seq, 10]."""
    device = "cpu"

    def __init__(self, script=(7, 8), eos=EOS, scores=None):
        self.calls, self.script = [], list(script)
        self.generation_config = types.SimpleNamespace(eos_token_id=eos)
        self.scores = scores  # an explicit last-position row per call instead of the script

    def __call__(self, input_ids, past_key_values, use_cache):
        self.calls.append((input_ids.tolist(), past_key_values, use_cache))
        logits = torch.zeros(1, input_ids.shape[1], 10)
        if self.scores is not None:
            logits[0, -1] = torch.tensor(self.scores.pop(0))
        else:
            logits[0, -1, self.script.pop(0) if self.script else EOS] = 1.0
        return types.SimpleNamespace(logits=logits)


@pytest.fixture
def loaded(monkeypatch):
    """_load stood in for: a tokenizer and a model made per session, watched until freed."""
    box = types.SimpleNamespace(refs=[], freed=[], last=None)

    def load():
        tok, model = Tokenizer(), Model()
        box.refs[:] = [weakref.ref(tok), weakref.ref(model)]
        box.last = (tok.calls, model.calls)
        return tok, model
    monkeypatch.setattr(translate, "_load", load)
    monkeypatch.setattr(translate.torch.backends.mps, "is_available", lambda: True)
    gone = lambda: all(r() is None for r in box.refs)  # whether both were freed when MPS's cache was emptied
    monkeypatch.setattr(translate.torch.mps, "empty_cache", lambda: box.freed.append(gone()))
    return box


def test_session_generates_greedily_and_returns_only_the_new_text(loaded):
    with translate.session() as tr:
        assert tr("Hello there.", "es", "Hi.") == "t7 t8"  # no prompt token, no surrounding whitespace
    (tok_calls, model_calls) = loaded.last
    (messages, kw), = tok_calls
    assert messages == [{"role": "user", "content": translate.prompt("Hello there.", "es", "Hi.")}]
    assert kw == {"add_generation_prompt": True, "return_tensors": "pt", "return_dict": True}
    # The prompt once, then each new token alone, all on one KV cache: no generate() (see _greedy)
    assert [ids for ids, _, _ in model_calls] == [[[1, 2, 3]], [[7]], [[8]]]
    assert len({id(cache) for _, cache, _ in model_calls}) == 1 and all(use for _, _, use in model_calls)
    assert loaded.freed == [True]


def test_greedy_applies_hf_repetition_penalty_to_every_token_seen():
    # Token 2 (in the prompt) scores 1.04 and token 5 scores 1.0: divided by 1.05, 2 drops below 5.
    # Token 3 (in the prompt) at -0.5 is multiplied, never lifted.
    row = [0, 0, 1.04, -0.5, 0, 1.0, 0, 0, 0, 0]
    model = Model(scores=[row, [0] * 9 + [1.0]])
    assert translate._greedy(model, torch.tensor([[1, 2, 3]])) == [5]
    # Seen tokens include the ones just made: 5 at 1.0 now loses to 6 at 0.99
    model = Model(scores=[row, [0, 0, 0, 0, 0, 1.0, 0.99, 0, 0, 0], [0] * 9 + [1.0]])
    assert translate._greedy(model, torch.tensor([[1, 2, 3]])) == [5, 6]


def test_greedy_stops_at_max_new_tokens_and_takes_a_list_of_eos(monkeypatch):
    monkeypatch.setattr(translate, "MAX_NEW_TOKENS", 4)
    model = Model(script=[7, 8, 7, 8, 7, 8])
    assert translate._greedy(model, torch.tensor([[1]])) == [7, 8, 7, 8]
    assert len(model.calls) == 4
    assert translate._greedy(Model(script=[7, 4], eos=[4, EOS]), torch.tensor([[1]])) == [7]


def test_session_frees_the_model_on_exit_even_after_an_error(loaded):
    with pytest.raises(RuntimeError):
        with translate.session() as tr:
            tr("Hello.", "de")
            raise RuntimeError("the stage failed")
    assert loaded.freed == [True]


def test_load_reads_the_local_folder_only_and_says_when_the_model_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("VS_MODELS_DIR", str(tmp_path))
    seen = []

    class Auto:
        @staticmethod
        def from_pretrained(path, **kw):
            seen.append(("tokenizer", path, kw))
            return "tokenizer"

    class Net:
        @staticmethod
        def from_pretrained(path, **kw):
            seen.append(("model", path, kw))
            return types.SimpleNamespace(to=lambda device: seen.append(("to", device)) or types.SimpleNamespace(
                eval=lambda: "model"))
    monkeypatch.setattr(translate, "AutoTokenizer", Auto)
    monkeypatch.setattr(translate, "HunYuanDenseV1ForCausalLM", Net)
    monkeypatch.setattr(translate.torch.backends.mps, "is_available", lambda: True)
    with pytest.raises(RpcError) as e:
        translate._load()
    assert (e.value.code, str(e.value), seen) == ("model_missing", "Download Translator (Hy-MT3 1.8B) in Models first.",
                                                  [])
    (tmp_path / translate.MODEL).mkdir()
    (tmp_path / translate.MODEL / ".complete").touch()
    path = str(tmp_path / translate.MODEL)
    assert translate._load() == ("tokenizer", "model")
    assert seen == [("tokenizer", path, {"local_files_only": True}),
                    ("model", path, {"dtype": torch.bfloat16, "local_files_only": True}), ("to", "mps")]


# --- the real model (opt-in: VS_TEST_MODELS_DIR) -----------------------------------------------------------------

@pytest.mark.model
def test_real_translation_into_spanish_and_japanese(monkeypatch):
    d = os.environ.get("VS_TEST_MODELS_DIR")
    if not d or not (Path(d) / models.TRANSLATOR / ".complete").exists():
        pytest.skip("set VS_TEST_MODELS_DIR to a models dir with the translator")
    monkeypatch.setenv("VS_MODELS_DIR", d)  # read only
    with translate.session() as tr:
        for target in ("es", "ja"):
            out = tr("Good morning, how are you today?", target)
            assert out and "[Source Text]" not in out, (target, out)


@pytest.mark.model
def test_real_a_long_line_then_another_in_one_session(monkeypatch):
    """A dub's first two lines: on torch 2.6 + macOS 27 a second generate() after a long one corrupted the heap
    (SIGTRAP in malloc); plain forward passes never did."""
    d = os.environ.get("VS_TEST_MODELS_DIR")
    if not d or not (Path(d) / models.TRANSLATOR / ".complete").exists():
        pytest.skip("set VS_TEST_MODELS_DIR to a models dir with the translator")
    monkeypatch.setenv("VS_MODELS_DIR", d)  # read only
    first = ("Welcome back to the workshop. Today I want to show you how I restore an old wooden chair from my "
             "grandmother. It sat in her kitchen for 40 years, and you can see every one of them.")
    second = "How long did all of that sanding take you, from start to finish?"
    third = ("First I take off the old finish with a gentle scraper. I work slowly along the grain so the wood is not "
             "torn. It took me about two evenings, mostly because of the carved back.")
    with translate.session() as tr:
        assert "taller" in tr(first, "es", second)
        assert "lijado" in tr(second, "es", f"{first} {third}")
