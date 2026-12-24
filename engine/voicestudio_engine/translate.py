"""Translation for Dub: Hy-MT3 1.8B (tencent/Hy-MT3-1.8B) on transformers + torch, on MPS in bf16, from the local
models dir only. torch and transformers are imported at the top (a first import inside a meta-device context fails),
so only Dub's translate stage imports this module (dub._session()): imported earlier, transformers would read the
Hub settings before the server turns the network off and add seconds to every engine start. Another model is a
change to this module alone."""
import contextlib
import gc

import torch
from transformers import AutoTokenizer, DynamicCache
from transformers.models.hunyuan_v1_dense.modeling_hunyuan_v1_dense import HunYuanDenseV1ForCausalLM

from . import models, tts
from .rpc import RpcError

MODEL = models.TRANSLATOR
MAX_NEW_TOKENS = 256
REPETITION_PENALTY = 1.05


def prompt(text, target, context=""):
    """The model card's prompts: with the neighbouring lines' original text as background, or the plain one."""
    name = tts.LANGUAGES[target]
    if context.strip():
        return (f"[Background Information]\n{context}\nPlease translate the following text into {name}, taking the "
                f"provided background information into consideration.\n[Source Text]\n{text}")
    return (f"Translate the following text into {name}. Note that you should only output the translated result "
            f"without any additional explanation:\n\n{text}")


def _load():
    if not models._installed(MODEL):
        raise RpcError("model_missing", f"Download {models.MANIFEST[MODEL].name} in Models first.")
    path = str(models.models_dir() / MODEL)
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
    model = HunYuanDenseV1ForCausalLM.from_pretrained(path, dtype=torch.bfloat16, local_files_only=True)
    return tokenizer, model.to(device).eval()


@torch.inference_mode()
def _greedy(model, input_ids):
    """The new token ids, greedy, with transformers' repetition penalty (a seen token's score divided by it when
    positive, multiplied when negative). The forward pass runs on the model's device with its KV cache; each token
    is chosen on the CPU. Not model.generate(): on torch 2.6 (pinned by chatterbox-tts) and macOS 27, a second
    generate() on MPS after a long one corrupts the heap and the engine dies of SIGTRAP; plain forward passes don't."""
    eos = model.generation_config.eos_token_id
    eos = set(eos) if isinstance(eos, (list, tuple)) else {eos}
    cache, seen, out = DynamicCache(), set(input_ids[0].tolist()), []
    step = input_ids.to(model.device)
    for _ in range(MAX_NEW_TOKENS):
        scores = model(input_ids=step, past_key_values=cache, use_cache=True).logits[0, -1].float().cpu()
        idx = torch.tensor(sorted(seen))
        s = scores[idx]
        scores[idx] = torch.where(s > 0, s / REPETITION_PENALTY, s * REPETITION_PENALTY)
        token = int(scores.argmax())
        if token in eos:
            break
        out.append(token)
        seen.add(token)
        step = torch.tensor([[token]], device=model.device)
    return out


@contextlib.contextmanager
def session():
    """tr(text, target, context="") -> the translation into `target` (a tts.LANGUAGES code), greedy. The model is in
    memory for the block only: dropped on the way out (also after an error) and MPS's cache emptied, so the next
    model (Chatterbox) finds the memory given back."""
    tokenizer, model = _load()

    def tr(text, target, context=""):
        ids = tokenizer.apply_chat_template([{"role": "user", "content": prompt(text, target, context)}],
                                            add_generation_prompt=True, return_tensors="pt", return_dict=True)
        return tokenizer.decode(_greedy(model, ids["input_ids"]), skip_special_tokens=True).strip()
    try:
        yield tr
    finally:
        del tokenizer, model  # tr's references too: a caller still holding tr holds no model
        gc.collect()
        if torch.backends.mps.is_available():
            torch.mps.empty_cache()
