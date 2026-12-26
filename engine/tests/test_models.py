import dataclasses, hashlib, io, os, subprocess, sys, threading, time, types, zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest

from voicestudio_engine import models, rpc


@pytest.fixture(autouse=True)
def models_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("VS_MODELS_DIR", str(tmp_path))
    return tmp_path


def call(method, params=None):
    out = []
    rpc.handle({"id": "1", "method": method, "params": params or {}}, send=out.append)
    return out[-1], [m for m in out if m.get("event")]


def fake_download(fail=False):
    def snapshot_download(repo_id, revision, local_dir, allow_patterns=None):
        os.makedirs(local_dir, exist_ok=True)
        open(os.path.join(local_dir, "weights.bin"), "wb").write(b"x" * 10)
        if fail:
            raise OSError("network down")
        return local_dir
    return snapshot_download


def installed(mid):
    return {m["id"]: m["installed"] for m in call("models.list")[0]["result"]}[mid]


ALL = ["whisper-large-v3-turbo", "chatterbox-mlx-v3", "s3tokenizer-v2", "chatterbox-multilingual", "kim-vocal-2-mlx",
       "nemotron-3-diarization", "campplus-voxceleb", "qwen3-tts-voicedesign-8bit", "voxcpm2-8bit", "hy-mt3-1.8b"]


def test_list_reports_not_installed_initially():
    result = call("models.list")[0]["result"]
    assert [m["id"] for m in result] == ALL
    assert not any(m["installed"] for m in result)


def test_list_names_and_features():
    # chatterbox-multilingual is now the slower, higher-quality TTS for the languages routed to it
    result = {m["id"]: (m["name"], m["feature"]) for m in call("models.list")[0]["result"]}
    assert result["chatterbox-multilingual"] == ("Chatterbox (high quality, slower)", "tts-hq")
    assert result["chatterbox-mlx-v3"][1] == result["s3tokenizer-v2"][1] == "tts"
    assert all(name for name, _ in result.values())


def test_tts_models_are_pinned_with_their_offline_files():
    mlx, tok = models.MANIFEST["chatterbox-mlx-v3"], models.MANIFEST["s3tokenizer-v2"]
    assert (mlx.repo, mlx.revision) == ("mlx-community/chatterbox-multilingual-v3",
                                        "03565773edd72e949572557597af8063bb49a18a")
    assert (tok.repo, tok.revision) == ("mlx-community/S3TokenizerV2", "e0c9886f0e1c35ae85b1f27277416fb19fc72bec")
    assert "Cangjie5_TC.json" in mlx.allow_patterns  # Chinese reads it from the model folder, not the Hub
    assert tok.license.startswith("apache-2.0") and mlx.license.startswith("mit")


def test_design_models_are_pinned_with_the_files_mlx_audio_loads():
    qwen, vox = models.MANIFEST["qwen3-tts-voicedesign-8bit"], models.MANIFEST["voxcpm2-8bit"]
    assert (qwen.repo, qwen.revision, qwen.approx_bytes) == ("mlx-community/Qwen3-TTS-12Hz-1.7B-VoiceDesign-8bit",
                                                             "f90d617701d9f7f4ca499291e0b57f2b3c2fd2ee", 3_080_066_057)
    assert set(qwen.allow_patterns) == {"config.json", "generation_config.json", "model.safetensors", "vocab.json",
                                        "merges.txt", "tokenizer_config.json", "speech_tokenizer/config.json",
                                        "speech_tokenizer/model.safetensors"}
    assert (vox.repo, vox.revision, vox.approx_bytes) == ("mlx-community/VoxCPM2-8bit",
                                                          "d52725898a0675703f7f9ddc5a4d1a3cdbb99032", 3_225_461_623)
    assert set(vox.allow_patterns) == {"config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json",
                                       "special_tokens_map.json"}
    assert (qwen.feature, qwen.license, vox.feature, vox.license) == ("design", "apache-2.0", "design", "apache-2.0")


def pkuseg_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("features.msgpack", b"f" * 100)
        z.writestr("weights.npz", b"w" * 100)
    return buf.getvalue()


@pytest.fixture
def pkuseg(monkeypatch):
    """chatterbox-mlx-v3's extra (non-Hugging-Face) file served by a fake fetch; `.urls` lists what was fetched."""
    body, urls = pkuseg_zip(), []
    spec = models.MANIFEST["chatterbox-mlx-v3"]
    (url, _, folder), = spec.extras
    monkeypatch.setitem(models.MANIFEST, "chatterbox-mlx-v3", dataclasses.replace(
        spec, extras=((url, hashlib.sha256(body).hexdigest(), folder),)))

    def fetch(u, path):
        urls.append(u)
        open(path, "wb").write(body)

    monkeypatch.setattr(models, "fetch", fetch)
    monkeypatch.setattr(models, "snapshot_download", fake_download())
    return types.SimpleNamespace(urls=urls, url=url, folder=folder)


def test_analyze_models_are_pinned():
    kim, nem, cam = (models.MANIFEST[m] for m in ALL[4:7])
    assert {kim.feature, nem.feature, cam.feature} == {"analyze"}
    assert (kim.repo, kim.revision) == ("mlx-community/mel-roformer-kim-vocal-2-mlx",
                                        "64cbfcb004e39430e5f584552c05949440ec39ce")
    assert set(kim.allow_patterns) == {"config.json", "model.safetensors", "LICENSE"}
    # both sources, as they disagree: the MLX copy's LICENSE (MIT) and mlx-audio's note of the author's tag (GPL-3.0)
    assert all(s in kim.license for s in ("MIT", "GPL-3.0", "June 2025", "non-commercial", "Re-check before release"))
    assert (nem.repo, nem.revision, nem.license) == ("mlx-community/Nemotron-3-Diarization",
                                                     "59ed2dbfc1346dcea9d423c71306a3a2499c568f", "openmdw-1.1")
    assert cam.repo is None and cam.license == "apache-2.0"
    (url, sha256, _), = cam.extras
    assert url.endswith("/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx")
    assert sha256 == "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5"


@pytest.fixture
def campplus(monkeypatch):
    """campplus-voxceleb (no Hub repo, one raw file) served by a fake fetch."""
    body, urls = b"onnx" * 100, []
    spec = models.MANIFEST["campplus-voxceleb"]
    (url, _, folder), = spec.extras
    monkeypatch.setitem(models.MANIFEST, "campplus-voxceleb", dataclasses.replace(
        spec, extras=((url, hashlib.sha256(body).hexdigest(), folder),)))
    monkeypatch.setattr(models, "fetch", lambda u, path: (urls.append(u), open(path, "wb").write(body)))
    monkeypatch.setattr(models, "snapshot_download", lambda **kw: pytest.fail("no Hub repo to download"))
    return types.SimpleNamespace(urls=urls, url=url, folder=folder, body=body)


def test_a_model_without_a_hub_repo_saves_its_raw_file(campplus, models_dir):
    assert "result" in call("models.download", {"id": "campplus-voxceleb"})[0]
    dest = models_dir / "campplus-voxceleb"
    assert campplus.urls == [campplus.url]
    assert (dest / campplus.folder / campplus.url.rsplit("/", 1)[1]).read_bytes() == campplus.body
    assert sorted(p.name for p in dest.iterdir()) == [".complete", campplus.folder]  # no .part left
    assert installed("campplus-voxceleb")


def test_a_raw_file_with_the_wrong_checksum_is_not_installed(campplus, monkeypatch, models_dir):
    monkeypatch.setattr(models, "fetch", lambda u, path: open(path, "wb").write(b"not it"))
    assert call("models.download", {"id": "campplus-voxceleb"})[0]["error"]["code"] == "download_failed"
    assert not installed("campplus-voxceleb")
    assert list((models_dir / "campplus-voxceleb").iterdir()) == []


def test_pkuseg_model_is_pinned():
    # Chinese segmentation (pkuseg) downloads this into ~/.pkuseg at runtime unless the model install brings it
    (url, sha256, folder), = models.MANIFEST["chatterbox-mlx-v3"].extras
    assert url == "https://github.com/explosion/spacy-pkuseg/releases/download/v0.0.26/spacy_ontonotes.zip"
    assert sha256 == "b216e7f92de7ae285aeab8feba2faa8ea8216e5995ff6fb3d391cc8356db1bfe"
    assert folder == "spacy_ontonotes"


def test_download_fetches_verifies_and_unpacks_extras(pkuseg, models_dir):
    assert "result" in call("models.download", {"id": "chatterbox-mlx-v3"})[0]
    folder = models_dir / "chatterbox-mlx-v3" / pkuseg.folder
    assert pkuseg.urls == [pkuseg.url]
    assert (folder / "features.msgpack").read_bytes() == b"f" * 100 and (folder / "weights.npz").exists()
    assert [p.name for p in folder.parent.iterdir() if p.suffix in (".zip", ".part")] == []  # the archive is gone
    assert installed("chatterbox-mlx-v3")


def test_extra_with_wrong_checksum_is_not_installed(pkuseg, monkeypatch, models_dir):
    monkeypatch.setattr(models, "fetch", lambda u, path: open(path, "wb").write(b"not the archive"))
    assert call("models.download", {"id": "chatterbox-mlx-v3"})[0]["error"]["code"] == "download_failed"
    assert not installed("chatterbox-mlx-v3")
    assert not (models_dir / "chatterbox-mlx-v3" / pkuseg.folder).exists()


def test_download_is_never_answered_by_a_tts_load(monkeypatch):
    # tts replaces huggingface_hub.snapshot_download while a model loads; a download in another thread
    # must still reach the real one
    import huggingface_hub
    from huggingface_hub import _snapshot_download, constants
    seen = []
    monkeypatch.setattr(constants, "HF_HUB_OFFLINE", constants.HF_HUB_OFFLINE)  # a download turns it off
    monkeypatch.setattr(_snapshot_download, "snapshot_download", lambda **kw: seen.append(kw["repo_id"]))
    monkeypatch.setattr(huggingface_hub, "snapshot_download", lambda **kw: pytest.fail("the load's stand-in"))
    models.snapshot_download(repo_id="mlx-community/S3TokenizerV2")
    assert seen == ["mlx-community/S3TokenizerV2"]


def test_download_emits_progress_and_marks_complete(monkeypatch):
    monkeypatch.setattr(models, "snapshot_download", fake_download())
    resp, events = call("models.download", {"id": "whisper-large-v3-turbo"})
    assert resp["result"]["path"].endswith("whisper-large-v3-turbo")
    assert events and all(0 < e["fraction"] <= 1 for e in events)
    assert installed("whisper-large-v3-turbo")


def test_partial_download_not_installed(monkeypatch, models_dir):
    monkeypatch.setattr(models, "snapshot_download", fake_download(fail=True))
    assert call("models.download", {"id": "whisper-large-v3-turbo"})[0]["error"]["code"] == "download_failed"
    assert not installed("whisper-large-v3-turbo")
    assert not (models_dir / "whisper-large-v3-turbo" / ".complete").exists()
    monkeypatch.setattr(models, "snapshot_download", fake_download())
    assert "result" in call("models.download", {"id": "whisper-large-v3-turbo"})[0]
    assert installed("whisper-large-v3-turbo")


def test_concurrent_downloads_of_same_model_download_once(monkeypatch):
    calls, real = [], fake_download()

    def slow(**kwargs):
        calls.append(1)
        time.sleep(0.3)  # long enough for the second request to arrive mid-download
        return real(**kwargs)

    monkeypatch.setattr(models, "snapshot_download", slow)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: call("models.download", {"id": "whisper-large-v3-turbo"})[0], range(2)))
    assert len(calls) == 1
    assert all(r["result"]["path"].endswith("whisper-large-v3-turbo") for r in results)


@pytest.fixture
def held_download(monkeypatch):
    """A whisper download that has written some bytes and runs until `.release` is set; `.thread` runs it."""
    started, release = threading.Event(), threading.Event()

    def held(repo_id, revision, local_dir, allow_patterns=None):
        os.makedirs(local_dir, exist_ok=True)
        open(os.path.join(local_dir, "weights.bin"), "wb").write(b"x" * 1000)
        started.set()
        release.wait(5)
        return local_dir

    monkeypatch.setattr(models, "snapshot_download", held)
    first = threading.Thread(target=call, args=("models.download", {"id": "whisper-large-v3-turbo"}))
    first.start()
    assert started.wait(5)
    yield types.SimpleNamespace(release=release, thread=first)
    release.set()
    first.join()


def test_size_skips_a_file_gone_since_the_listing(models_dir, monkeypatch):
    # the hub renames each .incomplete file once it is done, at any moment of a poll
    (models_dir / "a.bin").write_bytes(b"x" * 10)
    (models_dir / "b.incomplete").write_bytes(b"x" * 5)
    real = Path.is_file

    def is_file(self):
        found = real(self)
        if self.suffix == ".incomplete":
            self.unlink()  # renamed right after the check, as far as this listing goes
        return found
    monkeypatch.setattr(Path, "is_file", is_file)
    assert models._size(models_dir) == 10


def test_progress_goes_on_after_a_poll_fails(monkeypatch):
    # a failed poll stopped the progress thread: the bar froze for the rest of the download
    real, polls = models._size, []

    def size(path):
        polls.append(path)
        if len(polls) == 1:
            raise FileNotFoundError(path)
        return real(path)

    def download(**kwargs):
        fake_download()(**kwargs)
        deadline = time.time() + 5
        while len(polls) < 2 and time.time() < deadline:
            time.sleep(0.05)
        return kwargs["local_dir"]
    monkeypatch.setattr(models, "_size", size)
    monkeypatch.setattr(models, "snapshot_download", download)
    resp, events = call("models.download", {"id": "whisper-large-v3-turbo"})
    assert "result" in resp and "Downloading" in [e["message"] for e in events]


def test_list_reports_a_download_in_progress(held_download):
    # A reopened tab must see the running download, not a fresh "Download" button.
    downloading = {m["id"]: m["downloading"] for m in call("models.list")[0]["result"]}
    assert downloading == {mid: mid == "whisper-large-v3-turbo" for mid in ALL}
    held_download.release.set()
    held_download.thread.join()
    assert not any(m["downloading"] for m in call("models.list")[0]["result"])


def test_second_download_reports_progress_while_waiting(held_download):
    # Without this, a second tab shows 0% until the first download ends.
    seen = []

    def send(msg):
        seen.append(msg)
        if msg.get("message") == "Downloading":
            held_download.release.set()  # proof arrived; let the first download finish

    rpc.handle({"id": "2", "method": "models.download", "params": {"id": "whisper-large-v3-turbo"}}, send=send)
    progress = [m for m in seen if m.get("event")]
    assert progress[0]["message"] == "Downloading" and 0 < progress[0]["fraction"] < 1
    assert "result" in seen[-1]


def test_list_works_offline(models_dir):
    # Fresh process: listing must not even import the network library.
    code = ("from voicestudio_engine import models; models.list_models({}, None); import sys; "
            "assert 'huggingface_hub' not in sys.modules")
    subprocess.run([sys.executable, "-c", code], check=True, env=dict(os.environ, VS_MODELS_DIR=str(models_dir)))


def test_unknown_model():
    assert call("models.download", {"id": "nope"})[0]["error"]["code"] == "unknown_model"


def test_engine_requires_models_dir():
    env = {k: v for k, v in os.environ.items() if k != "VS_MODELS_DIR"}
    assert subprocess.run([sys.executable, "-m", "voicestudio_engine"], env=env, stdin=subprocess.DEVNULL).returncode == 2


def test_engine_starts_offline(engine):
    assert engine.call("1", "debug.env", {"name": "HF_HUB_OFFLINE"})[0]["result"] == "1"
