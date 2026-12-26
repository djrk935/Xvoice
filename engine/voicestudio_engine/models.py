"""Model manifest and downloads. Installed <=> <VS_MODELS_DIR>/<id>/.complete exists."""
import hashlib
import os
import shutil
import threading
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .rpc import RpcError, register


@dataclass(frozen=True)
class ModelSpec:
    name: str
    repo: str | None  # None: nothing on the Hub, only `extras`
    revision: str | None
    feature: str
    approx_bytes: int  # on disk once installed
    license: str
    allow_patterns: tuple = ()
    extras: tuple = ()  # (url, sha256, folder) from outside the Hub: a zip is unpacked into <id>/<folder>, any other
    # file saved as <id>/<folder>/<its name>


TRANSLATOR = "hy-mt3-1.8b"  # Dub's translator, named here so Dub can ask for it without importing torch
MANIFEST = {
    "whisper-large-v3-turbo": ModelSpec(
        "Whisper Large v3 Turbo", "mlx-community/whisper-large-v3-turbo", "a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb",
        "stt", 1_613_979_758, "mit (upstream openai/whisper-large-v3-turbo)"),
    "chatterbox-mlx-v3": ModelSpec(
        "Chatterbox Multilingual", "mlx-community/chatterbox-multilingual-v3",
        "03565773edd72e949572557597af8063bb49a18a", "tts", 2_773_298_533,
        "mit (with the spacy-pkuseg Chinese segmenter, mit)",
        ("config.json", "model.safetensors", "tokenizer.json", "Cangjie5_TC.json"),
        # Chinese word segmentation (spacy-pkuseg's model, release v0.0.26): pkuseg fetches it into ~/.pkuseg on
        # first use otherwise. Both TTS backends load it from here.
        (("https://github.com/explosion/spacy-pkuseg/releases/download/v0.0.26/spacy_ontonotes.zip",
          "b216e7f92de7ae285aeab8feba2faa8ea8216e5995ff6fb3d391cc8356db1bfe", "spacy_ontonotes"),)),
    "s3tokenizer-v2": ModelSpec(
        "Chatterbox speech tokenizer", "mlx-community/S3TokenizerV2", "e0c9886f0e1c35ae85b1f27277416fb19fc72bec",
        "tts", 494_869_110, "apache-2.0 (upstream FunAudioLLM/CosyVoice2-0.5B; model card silent)",
        ("config.json", "model.safetensors")),
    "chatterbox-multilingual": ModelSpec(
        "Chatterbox (high quality, slower)", "ResembleAI/chatterbox", "5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18",
        "tts-hq", 3_208_951_748, "mit",
        # the files chatterbox-tts 0.1.7's multilingual loader reads (conds.pt: the voice Studio Default was made with)
        ("ve.pt", "t3_mtl23ls_v2.safetensors", "s3gen.pt", "grapheme_mtl_merged_expanded_v1.json",
         "conds.pt", "Cangjie5_TC.json")),
    "kim-vocal-2-mlx": ModelSpec(
        "Voice separator (Kim Mel-RoFormer)", "mlx-community/mel-roformer-kim-vocal-2-mlx",
        "64cbfcb004e39430e5f584552c05949440ec39ce", "analyze", 456_485_796,
        "Unclear: MIT per the MLX conversion's LICENSE file, but GPL-3.0 per the weights author's June 2025 tag "
        "(noted in mlx-audio); training data non-commercial. Re-check before release.",
        ("config.json", "model.safetensors", "LICENSE")),
    "nemotron-3-diarization": ModelSpec(
        "Speaker finder (Nemotron-3 Diarization)", "mlx-community/Nemotron-3-Diarization",
        "59ed2dbfc1346dcea9d423c71306a3a2499c568f", "analyze", 198_633_741, "openmdw-1.1",
        ("config.json", "model.safetensors")),
    "campplus-voxceleb": ModelSpec(
        "Speaker check (CAM++)", None, None, "analyze", 29_596_979, "apache-2.0", (),
        (("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
          "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
          "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5", "onnx"),)),
    # Design: Qwen3-TTS for its 10 languages, VoxCPM2 for the other Chatterbox languages (design.ROUTING)
    "qwen3-tts-voicedesign-8bit": ModelSpec(
        "Voice designer (Qwen3-TTS VoiceDesign)", "mlx-community/Qwen3-TTS-12Hz-1.7B-VoiceDesign-8bit",
        "f90d617701d9f7f4ca499291e0b57f2b3c2fd2ee", "design", 3_080_066_057, "apache-2.0",
        ("config.json", "generation_config.json", "model.safetensors", "vocab.json", "merges.txt",
         "tokenizer_config.json", "speech_tokenizer/config.json", "speech_tokenizer/model.safetensors")),
    "voxcpm2-8bit": ModelSpec(
        "Voice designer (VoxCPM2)", "mlx-community/VoxCPM2-8bit", "d52725898a0675703f7f9ddc5a4d1a3cdbb99032",
        "design", 3_225_461_623, "apache-2.0",
        ("config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json")),
    # Dub's translator (translate.py), on transformers + torch
    TRANSLATOR: ModelSpec(
        "Translator (Hy-MT3 1.8B)", "tencent/Hy-MT3-1.8B", "3e6f986e50bc409f31168973183bf653b236174d", "translate",
        3_591_907_542, "apache-2.0",
        ("config.json", "generation_config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json",
         "special_tokens_map.json", "chat_template.jinja", "LICENSE.txt")),
}
_locks = {mid: threading.Lock() for mid in MANIFEST}  # two tabs downloading one model must not share a folder
# One heavy model in memory at a time: each Analyze & Clone or Dub stage that loads a model holds this, then TTS's
# lock, then Whisper's (analyze._alone). Synthesis and transcription keep their own locks; they read this only to say
# what they wait for.
analyzing = threading.Lock()
analyzing_kind = ["analysis"]  # what holds `analyzing`: "analysis" or "dub" (named as in tts.HOLDERS)


def models_dir():
    return Path(os.environ["VS_MODELS_DIR"])


def _installed(mid):
    return (models_dir() / mid / ".complete").exists()


def _size(path):
    total = 0
    for f in Path(path).rglob("*"):
        try:
            total += f.stat().st_size if f.is_file() else 0
        except FileNotFoundError:  # the hub renamed a .incomplete file since the listing
            pass
    return total


def snapshot_download(**kwargs):
    # The engine runs with HF_HUB_OFFLINE=1; only an explicit download may touch the network.
    # From its own module: tts stands in for huggingface_hub.snapshot_download while a TTS model loads.
    from huggingface_hub import constants
    from huggingface_hub._snapshot_download import snapshot_download as real
    constants.HF_HUB_OFFLINE = False
    return real(**kwargs)


def fetch(url, path):
    with urllib.request.urlopen(url, timeout=60) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)


def _extra(dest, url, sha256, folder):
    """Downloads a pinned file and checks it. A zip is unpacked into dest/folder (a half-unpacked folder is
    replaced); any other file is saved as dest/folder/<its name>."""
    dest.mkdir(parents=True, exist_ok=True)
    part = dest / f"{folder}.zip.part"
    try:
        fetch(url, part)
        with open(part, "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != sha256:
                raise ValueError(f"{url} does not match its checksum")
        if not url.endswith(".zip"):
            (dest / folder).mkdir(exist_ok=True)
            os.replace(part, dest / folder / url.rsplit("/", 1)[1])
            return
        shutil.rmtree(dest / folder, ignore_errors=True)
        with zipfile.ZipFile(part) as z:
            z.extractall(dest / folder)
    finally:
        part.unlink(missing_ok=True)


@register("models.list")
def list_models(params, emit):
    return [{"id": mid, "name": s.name, "feature": s.feature, "approx_bytes": s.approx_bytes, "license": s.license,
             "installed": _installed(mid), "downloading": _locks[mid].locked()} for mid, s in MANIFEST.items()]


@register("models.download")
def download(params, emit):
    mid = params.get("id")
    spec = MANIFEST.get(mid)
    if spec is None:
        raise RpcError("unknown_model", str(mid))
    dest = models_dir() / mid
    done = threading.Event()

    def watch():  # byte progress = bytes on disk; works whatever the hub library reports
        while not done.wait(0.5):
            try:
                if dest.exists():
                    emit(min(0.99, _size(dest) / spec.approx_bytes), "Downloading")
            except OSError:  # a poll caught in the hub's own moves (a folder gone mid-walk): the next one counts
                pass

    # Started before the lock, so a caller waiting on another tab's download also sees real progress.
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        with _locks[mid]:
            if not _installed(mid):
                try:
                    if spec.repo:
                        snapshot_download(repo_id=spec.repo, revision=spec.revision, local_dir=str(dest),
                                          allow_patterns=list(spec.allow_patterns) or None)
                    for extra in spec.extras:
                        _extra(dest, *extra)
                except Exception as e:
                    raise RpcError("download_failed", str(e)) from e
                (dest / ".complete").touch()
    finally:
        done.set()
        watcher.join()
    emit(1.0, "Installed")
    return {"path": str(dest)}
