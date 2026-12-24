from conftest import Engine


def test_ping(engine):
    assert engine.call("1", "ping")[0] == {"id": "1", "result": {"version": "0.1.0"}}


def test_unknown_method(engine):
    assert engine.call("1", "nope")[0]["error"]["code"] == "unknown_method"


def test_malformed_line_does_not_kill_engine(engine):
    engine.send_raw("not json")
    bad, _ = engine.read_until(None)
    assert bad["error"]["code"] == "bad_params"
    assert engine.call("2", "ping")[0]["result"]


def test_handler_exception_is_internal_error(engine):
    assert engine.call("1", "debug.raise")[0]["error"]["code"] == "internal"
    assert engine.call("2", "ping")[0]["result"]


def test_stt_languages_over_stdio(engine):
    # The Mac app reaches the engine over stdio, not HTTP
    langs = engine.call("1", "stt.languages")[0]["result"]
    assert {"code": "en", "name": "English"} in langs


def test_narrate_and_clone_over_stdio(engine):
    # Milestone 3's methods must reach the Mac app too, not only the web page
    assert any(lang["code"] == "en" for lang in engine.call("1", "tts.languages")[0]["result"])
    assert "Ann" in engine.call("2", "clone.consent_phrase", {"name": "Ann"})[0]["result"]["phrase"]
    assert engine.call("3", "narrate.get", {"id": "nope"})[0]["error"]["code"] == "not_found"


def test_dub_methods_answer_over_stdio(tmp_path, monkeypatch):
    # the Mac app will reach Dub over stdio too
    monkeypatch.setenv("VS_RENDERS_DIR", str(tmp_path / "renders"))
    engine = Engine(tmp_path / "models")
    try:
        assert engine.call("1", "dub.list")[0] == {"id": "1", "result": []}
        for i, method in enumerate(("dub.get", "dub.lines", "dub.edit", "dub.speak", "dub.retarget", "dub.resume",
                                    "dub.cancel", "dub.delete")):
            assert engine.call(str(i), method, {"id": "nope"})[0]["error"]["code"] == "not_found"
    finally:
        engine.p.kill()
