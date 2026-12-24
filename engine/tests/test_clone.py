import asyncio, difflib, functools, io, json, re, subprocess, sys, threading, time, wave
import numpy as np
import pytest
from fastapi.testclient import TestClient

from voicestudio_engine import clone, rpc, server
from voicestudio_engine.rpc import RpcError
from test_server import BASE, PORT, SAME, client, raw_post, rpc_lines, spool, transcribe, web  # noqa: F401 (fixtures)
from test_stt import ffmpeg, installed, real_model, speech, wav_bytes, whisper  # noqa: F401 (fixtures)

PHRASE = re.compile(r"I, (.+), agree to let Voice Studio clone my voice\. My code is: ([a-z]+), ([a-z]+), (\d\d)\.")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def issue(name="Bob"):
    out = []
    rpc.handle({"id": "1", "method": "clone.consent_phrase", "params": {"name": name}}, send=out.append)
    return out[-1]


def code(excinfo):
    return excinfo.value.code


# --- the phrase -------------------------------------------------------------------------------

def test_phrase_names_the_person_and_carries_two_code_words_and_a_number():
    r = issue("  Bob \n Smith ")["result"]
    name, w1, w2, n = PHRASE.fullmatch(r["phrase"]).groups()
    assert name == "Bob Smith"
    assert w1 in clone.WORDS and w2 in clone.WORDS and w1 != w2
    assert 21 <= int(n) <= 99 and int(n) % 10  # said as two words ("forty-two"): no teens or round tens to confuse
    assert clone.check(r["token"]) == r["phrase"]


def test_every_phrase_is_new():
    assert len({issue()["result"]["phrase"] for _ in range(20)}) == 20


def test_code_words_are_about_200_plain_words_not_in_the_rest_of_the_phrase():
    assert 180 <= len(clone.WORDS) == len(set(clone.WORDS)) <= 220
    assert all(re.fullmatch("[a-z]+", w) for w in clone.WORDS)
    assert not {"i", "agree", "to", "let", "voice", "studio", "clone", "my", "code", "is", "no", "not"} & set(clone.WORDS)
    run_on = "iagreetoletvoicestudioclonemyvoicemycodeis"  # a code word is also found inside run-on words
    assert not [w for w in clone.WORDS if any(difflib.SequenceMatcher(None, w, run_on[i:i + n]).ratio() >= 0.8
                                              for n in range(3, len(w) + 3) for i in range(len(run_on) - n + 1))]


def test_two_code_words_are_never_alike(monkeypatch):
    # "kitten, kitten" would pass for "kitten, mitten"
    monkeypatch.setattr(clone, "WORDS", ("kitten", "mitten", "zebra"))
    assert all("zebra" in issue()["result"]["phrase"] for _ in range(30))


def test_the_name_never_says_part_of_the_code(monkeypatch):
    # "I, River 42, agree ... My code is: apple." would pass for "river, apple, 42"
    monkeypatch.setattr(clone, "WORDS", ("river", "apple", "lemon"))
    monkeypatch.setattr(clone, "NUMBERS", [42, 57])
    for _ in range(30):
        assert set(PHRASE.fullmatch(issue("River 42")["result"]["phrase"]).groups()[1:]) == {"apple", "lemon", "57"}


@pytest.mark.parametrize("name,err", [("", "empty_name"), ("   ", "empty_name"), (None, "empty_name"),
                                      ("x" * 101, "name_too_long")])
def test_phrase_needs_a_name(name, err):
    assert issue(name)["error"]["code"] == err


# --- the token --------------------------------------------------------------------------------

def swap_signature(token, other):
    return token.rsplit(".", 1)[0] + "." + other.rsplit(".", 1)[1]


@pytest.mark.parametrize("tamper", [
    lambda t, o: swap_signature(t, o),  # another phrase's signature
    lambda t, o: swap_signature(o, t),
    lambda t, o: t[:-1] + ("0" if t[-1] != "0" else "1"),
    lambda t, o: t.rsplit(".", 1)[0],
    lambda t, o: t + ".x", lambda t, o: "", lambda t, o: "not a token", lambda t, o: None, lambda t, o: "é.é"],
    ids=["their payload", "our payload", "signature", "unsigned", "extra part", "empty", "junk", "none", "unicode"])
def test_tampered_token_is_bad_token(tamper):
    token, other = issue()["result"]["token"], issue()["result"]["token"]
    with pytest.raises(RpcError) as e:
        clone.check(tamper(token, other))
    assert code(e) == "bad_token"


def test_token_from_another_server_process_is_bad_token():
    # the key is random per process: a restart invalidates every phrase issued before it
    token = subprocess.run([sys.executable, "-c", "from voicestudio_engine import clone; "
                            "print(clone.consent_phrase({'name': 'Bob'}, None)['token'])"],
                           capture_output=True, text=True, check=True).stdout.strip()
    assert token.count(".") == 1
    with pytest.raises(RpcError) as e:
        clone.check(token)
    assert code(e) == "bad_token"


def test_token_expires_after_10_minutes(monkeypatch):
    t0 = time.time()
    monkeypatch.setattr(clone, "clock", lambda: t0)
    r = issue()["result"]
    monkeypatch.setattr(clone, "clock", lambda: t0 + 599)
    assert clone.check(r["token"]) == r["phrase"]
    monkeypatch.setattr(clone, "clock", lambda: t0 + 601)
    with pytest.raises(RpcError) as e:
        clone.check(r["token"])
    assert code(e) == "expired"


# --- what Whisper heard ---------------------------------------------------------------------

TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
ONES = "one two three four five six seven eight nine".split()


def in_words(n, sep="-"):
    return f"{TENS[int(n) // 10 - 2]}{sep}{ONES[int(n) % 10 - 1]}"


@pytest.mark.parametrize("heard, ok", [
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {W1} {W2} {n}.", True),
    ("i bob agree to let voice studio clone my voice my code is {w1} {w2} {n}", True),
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {W1}, {W2}, {n_words}.", True),
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {w1} {w2} {n_spaced}.", True),
    ("I, Rob, agree to let Voice Studio clone my voice. My code is {w1} {w2} {n}.", True),  # the name misheard
    ("I have agreed to let Voice Studio clone my voice. My code is {W1}{W2}{n}.", True),  # as real Whisper wrote it
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {U1}{U2}{n}.", True),  # "DINNERSPINACH92"
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {w1}{w2}{n}.", True),  # "rabbitwalrus35"
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {W1}-{W2}-{n}.", True),
    ("I agree to let Voice Studio clone my voice. My code is {w1} {w2} {n}.", True),
    ("I agree to let Voice Studio clone voice. code is {w1} {w2} {n}", True),  # two words lost
    ("I agree to let Voice Studio clone voice. is {w1} {w2} {n}", False),  # three
    ("agree to let Voice Studio clone my voice. My code is {w1} {w2} {n}", False),  # nobody says "I agree"
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {w1} {w2}.", False),  # no number
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {w1} {n}.", False),  # a code word missing
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {w1} {w2} {other}.", False),  # another number
    ("{w1} {w2} {n}", False),
    ("I, Bob, do not agree to let Voice Studio clone my voice. My code is {w1} {w2} {n}.", False),
    ("I, Bob, don’t agree to let Voice Studio clone my voice. My code is {w1} {w2} {n}.", False),
    ("I, Bob, disagree to let Voice Studio clone my voice. My code is {w1} {w2} {n}.", False),
    # most of the phrase, saying the opposite (as real Whisper wrote what macOS `say` read)
    ("I, Bob, object to letting Voice Studio clone my voice. My code is {W1}{W2}{n}.", False),
    ("I, Bob, forbid Voice Studio to clone my voice. My code is: {w1}, {w2}, {n}.", False),
    ("Nobody agrees to let Voice Studio clone my voice. My code is: {w1}, {w2}, {n}.", False),
    ("I, Bob, am against letting Voice Studio clone my voice. My code is: {w1}, {w2}, {n}.", False),
    ("I, Bob, agree to let Voice Studio clone my voice. My code is: {w1}, {w2}, {n}. Actually, I take that back.", False),
    ("I, Bob, agree not to let Voice Studio clone my voice. My code is {w1} {w2} {n}.", False),
    ("I, Bob, agree to let Voice Studio clone his voice. My code is {w1} {w2} {n}.", False),
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {w1} {w2} {n}. No.", False),
    ("I, Bob, agree to let Voice Studio clone my voice. My code is {w1}, no, {w2} {n}.", False),
    ("No. I, Bob, agree to let Voice Studio clone my voice. My code is {w1} {w2} {n}.", False),
    ("I, never, agree to let Voice Studio clone my voice. My code is {w1} {w2} {n}.", False),
    ("Someone else agrees to let Voice Studio clone my voice. My code is {w1} {w2} {n}.", False),
    ("", False),
])
def test_what_was_heard(heard, ok):
    r = issue()["result"]
    _, w1, w2, n = PHRASE.fullmatch(r["phrase"]).groups()
    other = str(int(n) + 1 if int(n) % 10 != 9 else int(n) - 1)
    heard = heard.format(w1=w1, w2=w2, W1=w1.title(), W2=w2.title(), U1=w1.upper(), U2=w2.upper(), n=n,
                         n_words=in_words(n).title(),
                         n_spaced=in_words(n, " "), other=other)
    assert (clone.accept(r["token"], heard, b"RIFF") is not None) == ok


def code_of(monkeypatch, w1, w2, n):
    """A phrase whose code is w1, w2 (in either order) and n."""
    monkeypatch.setattr(clone, "WORDS", (w1, w2))
    monkeypatch.setattr(clone, "NUMBERS", [n])
    return issue()["result"]


@pytest.mark.parametrize("code, heard, ok", [
    # what real Whisper wrote for macOS `say` voices reading a code: run together, spelled by sound
    (("pasta", "jelly", 74), "I, Bob, agree to let Voice Studio clone my voice. My code is PastorJelly74.", True),
    (("forest", "rocket", 51), "I have agreed to let Voice Studio clone my voice. My code is Forrest Rocket 51.", True),
    (("sweater", "pumpkin", 57), "I, Bob, agree to let Voice Studio clone my voice. My code is weather pumpkin 57.", True),
    (("vanilla", "sparrow", 21), "I, Bob, agree to let Voice Studio clone my voice. My code is VANILLASPARRO21.", True),
    (("banana", "river", 42), "I, Bob, agree to let Voice Studio clone my voice. My code is apple, river, 42.", False),
    (("banana", "river", 42), "I, Bob, agree to let Voice Studio clone my voice. My code is river, river, 42.", False),
])
def test_code_words_spelled_by_sound(monkeypatch, code, heard, ok):
    r = code_of(monkeypatch, *code)
    assert (clone.accept(r["token"], heard, b"RIFF") is not None) == ok


def test_a_recording_of_every_code_word_and_number_is_refused():
    # one pre-made recording holding every word and number would otherwise match any phrase
    r = issue()["result"]
    every = " ".join(clone.WORDS) + " " + " ".join(map(str, clone.NUMBERS))
    assert clone.accept(r["token"], r["phrase"] + " " + every, b"RIFF") is None


def test_a_few_extra_words_are_fine():
    r = issue()["result"]
    assert clone.accept(r["token"], "Um, okay. " + r["phrase"] + " Is that right? Did that work?", b"RIFF")


def test_a_name_holding_a_refusal_word_can_still_consent():
    r = issue("Never Nobody")["result"]
    assert clone.accept(r["token"], r["phrase"], b"RIFF") is not None


def test_a_refusal_word_in_the_name_excuses_no_other_refusal():
    # the name "Bob Not" once let "I, Bob, do not agree" through: its "not" was taken for the name's
    r = issue("Bob Not")["result"]
    _, w1, w2, n = PHRASE.fullmatch(r["phrase"]).groups()
    heard = f"I, Bob, do not agree to let Voice Studio clone my voice. My code is: {w1}, {w2}, {n}."
    assert clone.accept(r["token"], heard, b"RIFF") is None


def test_the_name_may_be_misheard_but_not_padded():
    # Whisper may spell a name its own way, or as one more word ("Ee-fa" for "Aoife"), never as a sentence
    for heard, ok in (("I, Ee-fa, agree", True), ("I, Eva, agree", True), ("I, Ee fa Smith, agree", False)):
        r = issue("Aoife")["result"]
        _, w1, w2, n = PHRASE.fullmatch(r["phrase"]).groups()
        said = f"{heard} to let Voice Studio clone my voice. My code is {w1} {w2} {n}."
        assert (clone.accept(r["token"], said, b"RIFF") is not None) == ok, heard


def test_a_token_is_good_for_one_attempt():
    # mismatch -> the page asks for a new phrase; a replay of the same token is refused, heard or not
    r = issue()["result"]
    assert clone.accept(r["token"], "The quick brown fox.", b"RIFF") is None
    for attempt in (lambda: clone.accept(r["token"], r["phrase"], b"RIFF"), lambda: clone.check(r["token"])):
        with pytest.raises(RpcError) as e:
            attempt()
        assert code(e) == "bad_token"


# --- the consent it proves ------------------------------------------------------------------

def consented(monkeypatch=None, at=None):
    if at is not None:
        monkeypatch.setattr(clone, "clock", lambda: at)
    r = issue()["result"]
    return clone.accept(r["token"], r["phrase"], b"RIFF consent"), r["phrase"]


def test_the_record_keeps_what_whisper_heard_beside_the_phrase():
    # the record says what was heard, not only the words the page asked for
    r = issue()["result"]
    heard = "Um, okay. " + r["phrase"].replace("I, Bob,", "I, Rob,") + " Is that right?"
    with clone.consent(clone.accept(r["token"], heard, b"RIFF")) as (record, _):
        assert (record["text"], record["heard"]) == (r["phrase"], heard)


def test_consent_hands_over_the_record_and_recording_once(monkeypatch):
    cid, phrase = consented(monkeypatch, at=1797933600.0)  # 2026-12-22T10:00:00Z
    with clone.consent(cid) as (record, wav):
        assert record == {"kind": "spokenPhrase", "text": phrase, "heard": phrase, "date": "2026-12-22T10:00:00Z"}
        assert wav == b"RIFF consent"
    with pytest.raises(RpcError) as e:
        with clone.consent(cid):
            pass
    assert code(e) == "consent_required"


def test_consent_is_kept_when_its_use_fails():
    cid, _ = consented()
    with pytest.raises(RpcError) as e:
        with clone.consent(cid):
            raise RpcError("too_short", "That clip has less than 10 seconds of audio.")
    assert code(e) == "too_short"
    with clone.consent(cid) as (record, wav):
        assert wav == b"RIFF consent"


@pytest.mark.parametrize("crash", [RuntimeError("disk full"), asyncio.CancelledError()])
def test_consent_is_used_up_when_its_use_breaks_unexpectedly(crash):
    # fail closed: after a crash or a cancel the voice may already be saved
    cid, _ = consented()
    with pytest.raises(type(crash)):
        with clone.consent(cid):
            raise crash
    with pytest.raises(RpcError) as e:
        with clone.consent(cid):
            pass
    assert code(e) == "consent_required"


def test_consent_in_use_cannot_be_used_again_at_the_same_time():
    cid, _ = consented()
    with clone.consent(cid):
        with pytest.raises(RpcError) as e:
            with clone.consent(cid):
                pass
        assert code(e) == "consent_required"


def test_consent_expires_after_10_minutes(monkeypatch):
    t0 = time.time()
    cid, _ = consented(monkeypatch, at=t0)
    monkeypatch.setattr(clone, "clock", lambda: t0 + 601)
    with pytest.raises(RpcError) as e:
        with clone.consent(cid):
            pass
    assert code(e) == "consent_required"


@pytest.mark.parametrize("cid", [None, "", "nope", "1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b", ["list"]])
def test_unknown_consent_is_consent_required(cid):
    with pytest.raises(RpcError) as e:
        with clone.consent(cid):
            pass
    assert code(e) == "consent_required"


# --- POST /api/clone/consent --------------------------------------------------------------------

@pytest.fixture(autouse=True)
def voices(tmp_path, monkeypatch):
    monkeypatch.setenv("VS_VOICES_DIR", str(tmp_path / "voices"))
    monkeypatch.setenv("VS_TRASH_DIR", str(tmp_path / "trash"))
    return tmp_path / "voices"


def wav(s=2.0, rate=16000, channels=1, level=0.5):
    """`s` seconds of buzzy syllables (speech to stt's detector) as 16-bit WAV at any rate, mono or stereo."""
    t = np.arange(int(rate * s)) / rate
    pcm = (32767 * level * np.sign(np.sin(2 * np.pi * 150 * t)) * (t % 0.3 < 0.2)).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.repeat(pcm, channels).tobytes())
    return buf.getvalue()


@pytest.fixture(scope="module")
def float_wav(tmp_path_factory):
    d = tmp_path_factory.mktemp("float")
    (d / "in.wav").write_bytes(wav(2, 48000, 2))
    return ffmpeg(d / "f32.wav", "-i", d / "in.wav", "-c:a", "pcm_f32le").read_bytes()


def post_consent(client, token, data):
    return client.post("/api/clone/consent", params={"token": token}, content=data,
                       headers=SAME | {"Content-Type": "audio/wav"})


def speak(whisper, text):
    """The fake Whisper hears `text` in a 2 s recording."""
    whisper.segments = [(0.0, 2.0, " " + text)]


def test_phrase_over_http(client):
    (line,) = rpc_lines(client, {"method": "clone.consent_phrase", "params": {"name": "Bob"}})
    assert PHRASE.fullmatch(line["result"]["phrase"]) and line["result"]["token"]


@pytest.mark.parametrize("fmt", [(16000, 1), (44100, 2), (48000, 1), (22050, 2), "float"])
def test_consent_heard_in_any_wav(client, whisper, spool, float_wav, fmt):
    r = issue()["result"]
    speak(whisper, r["phrase"])
    resp = post_consent(client, r["token"], float_wav if fmt == "float" else wav(2, *fmt))
    assert resp.status_code == 200
    body = resp.json()
    assert (body["ok"], body["heard"]) == (True, r["phrase"]) and UUID_RE.fullmatch(body["consent_id"])
    (audio, kw), = whisper.calls
    assert kw["language"] == "en" and abs(len(audio) - 32000) < 400  # 16 kHz mono, whatever came in
    assert spool.clean()


def test_consent_not_heard(client, whisper, spool):
    r = issue()["result"]
    speak(whisper, "The quick brown fox jumps over the lazy dog.")
    resp = post_consent(client, r["token"], wav())
    assert resp.status_code == 200
    assert resp.json() == {"ok": False, "heard": "The quick brown fox jumps over the lazy dog."}
    assert spool.clean()


def test_consent_of_silence_is_not_heard(client, whisper):
    r = issue()["result"]
    speak(whisper, r["phrase"])
    assert post_consent(client, r["token"], wav(level=0)).json() == {"ok": False, "heard": ""}
    assert whisper.calls == []


@pytest.mark.parametrize("token", ["", "junk", "a.b"])
def test_consent_with_a_bad_token_is_400(client, whisper, token):
    resp = post_consent(client, token, wav())
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "bad_token"
    assert whisper.calls == []


def test_consent_without_a_token_is_400(client, whisper):
    resp = client.post("/api/clone/consent", content=wav(), headers=SAME)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "bad_token"


def test_consent_with_an_expired_token_is_400(client, whisper, monkeypatch):
    t0 = time.time()
    monkeypatch.setattr(clone, "clock", lambda: t0)
    token = issue()["result"]["token"]
    monkeypatch.setattr(clone, "clock", lambda: t0 + 601)
    resp = post_consent(client, token, wav())
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "expired"
    assert whisper.calls == []


def test_replayed_token_is_400(client, whisper):
    r = issue()["result"]
    speak(whisper, r["phrase"])
    assert post_consent(client, r["token"], wav()).json()["ok"] is True
    again = post_consent(client, r["token"], wav())
    assert again.status_code == 400 and again.json()["error"]["code"] == "bad_token"
    assert len(whisper.calls) == 1


def test_consent_over_10_mb_is_413(client, whisper, spool, monkeypatch):
    assert server.MAX_CONSENT == 10 * 1024 * 1024
    monkeypatch.setattr(server, "MAX_CONSENT", 1000)
    resp = post_consent(client, issue()["result"]["token"], wav())
    assert resp.status_code == 413 and resp.json()["error"]["code"] == "file_too_large"
    assert whisper.calls == [] and spool.clean()


def test_consent_going_over_the_cap_is_413_before_the_rest_arrives(web, whisper, monkeypatch):
    monkeypatch.setattr(server, "MAX_CONSENT", 1000)
    token = issue()["result"]["token"]
    status = asyncio.run(raw_post(server.create_app(PORT), "/api/clone/consent", b"x" * 600, b"x" * 600,
                                  content_type="audio/wav", query=f"token={token}".encode()))
    assert status == 413 and whisper.calls == []


@pytest.mark.parametrize("data", [b"", b"not a wav file at all", b"FORM\x00\x00\x00\x04AIFF", b"RIFF"],
                         ids=["empty", "text", "aiff", "cut"])
def test_consent_must_be_a_wav_and_the_phrase_stays_good(client, whisper, spool, data):
    r = issue()["result"]
    resp = post_consent(client, r["token"], data)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "bad_audio"
    assert whisper.calls == [] and spool.clean()
    speak(whisper, r["phrase"])
    assert post_consent(client, r["token"], wav()).json()["ok"] is True  # record again, same phrase


def test_unreadable_wav_is_400_and_the_phrase_stays_good(client, whisper, spool):
    r = issue()["result"]
    resp = post_consent(client, r["token"], b"RIFF\x24\x00\x00\x00WAVEjunk" + bytes(100))
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "unreadable_audio"
    assert spool.clean()
    speak(whisper, r["phrase"])
    assert post_consent(client, r["token"], wav()).json()["ok"] is True


def test_consent_is_busy_while_a_file_transcribes(client, whisper, spool):
    whisper.gate = threading.Event()
    t = threading.Thread(target=lambda: transcribe(client, wav_bytes(1)))
    t.start()
    assert whisper.inside.wait(5)
    r = issue()["result"]
    started = time.time()
    resp = post_consent(client, r["token"], wav())
    assert time.time() - started < 2  # at once, not queued behind the file
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "busy"
    whisper.gate.set()
    t.join(10)
    speak(whisper, r["phrase"])
    assert post_consent(client, r["token"], wav()).json()["ok"] is True  # the phrase wasn't used up


def test_consent_without_whisper_is_400(client, whisper, installed):
    (installed / ".complete").unlink()
    resp = post_consent(client, issue()["result"]["token"], wav())
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "model_missing"


# --- POST /api/clone/voice ----------------------------------------------------------------------

def save(client, data, **fields):
    return client.post("/api/clone/voice", files={"file": ("sample.wav", data, "audio/wav")},
                       data={"name": "Bob", "languages": "en"} | fields, headers=SAME)


@pytest.fixture
def heard(client, whisper):
    """(consent_id, phrase, consent recording) of a phrase the fake Whisper heard."""
    r = issue()["result"]
    speak(whisper, r["phrase"])
    recording = wav(3, 44100, 2)
    return post_consent(client, r["token"], recording).json()["consent_id"], r["phrase"], recording


def test_recorded_voice_is_saved_with_its_spoken_consent(client, heard, voices, spool):
    cid, phrase, recording = heard
    resp = save(client, wav(12), consent_id=cid, languages="en, sw")
    assert resp.status_code == 201
    v = resp.json()
    folder = voices / v["id"]
    assert json.loads((folder / "voice.json").read_text("utf-8")) == v
    assert (v["name"], v["source"], v["languages"]) == ("Bob", "recorded", ["en", "sw"])
    assert v["consent"] == {"kind": "spokenPhrase", "text": phrase, "heard": phrase, "date": v["consent"]["date"]}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", v["consent"]["date"])
    assert (folder / "consent.wav").read_bytes() == recording
    with wave.open(str(folder / "reference.wav")) as w:
        assert (w.getnchannels(), w.getframerate()) == (1, 24000)
    assert v["duration_s"] == pytest.approx(12, abs=0.1)
    assert spool.clean()


@pytest.mark.parametrize("cid", [None, "", "nope", "1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b"])
def test_voice_without_consent_is_refused(client, voices, spool, cid):
    resp = save(client, wav(12), **({} if cid is None else {"consent_id": cid}))
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "consent_required"
    assert not voices.exists() or list(voices.iterdir()) == []
    assert spool.clean()


def test_a_consent_saves_one_voice(client, heard, voices):
    assert save(client, wav(12), consent_id=heard[0]).status_code == 201
    again = save(client, wav(12), consent_id=heard[0])
    assert again.status_code == 400 and again.json()["error"]["code"] == "consent_required"
    assert len(list(voices.iterdir())) == 1


def test_an_expired_consent_is_refused(client, heard, voices, monkeypatch):
    monkeypatch.setattr(clone, "clock", lambda: time.time() + 601)
    resp = save(client, wav(12), consent_id=heard[0])
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "consent_required"
    assert not voices.exists() or list(voices.iterdir()) == []


def test_a_failed_save_keeps_the_consent(client, heard, voices, spool):
    resp = save(client, wav(5), consent_id=heard[0])
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "too_short"
    assert save(client, wav(12), consent_id=heard[0]).status_code == 201
    assert spool.clean()


# --- the real model (opt-in: VS_TEST_MODELS_DIR) ---------------------------------------------------

def say(tmp_path, text, out, *args):
    """`text` read by macOS `say` (default voice), as a WAV."""
    subprocess.run(["say", "-o", str(tmp_path / f"{out}.aiff"), text], check=True)
    return ffmpeg(tmp_path / f"{out}.wav", "-i", tmp_path / f"{out}.aiff", *args).read_bytes()


@pytest.mark.model
def test_real_spoken_consent_then_a_recorded_voice(web, real_model, speech, voices, tmp_path, monkeypatch):
    # fixed code words: random ones fail whenever Whisper mishears one (6 phrases in 376 in a sweep of four voices)
    monkeypatch.setattr(clone, "WORDS", ("apple", "river"))
    monkeypatch.setattr(clone, "NUMBERS", [42])
    said = functools.partial(say, tmp_path)

    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        phrase = lambda: rpc_lines(c, {"method": "clone.consent_phrase", "params": {"name": "Aoife"}})[-1]["result"]
        r, other = phrase(), phrase()
        recording = said(r["phrase"], "phrase", "-ac", "2", "-ar", "44100")
        ok = post_consent(c, r["token"], recording).json()
        assert ok["ok"] is True, ok
        no = post_consent(c, other["token"], said("The quick brown fox jumps over the lazy dog.", "fox")).json()
        assert no["ok"] is False and "fox" in no["heard"].lower()
        sample = ffmpeg(tmp_path / "me.wav", "-i", speech["me"], "-ac", "1", "-ar", "16000").read_bytes()
        resp = save(c, sample, name="Aoife", consent_id=ok["consent_id"])
    assert resp.status_code == 201, resp.text
    v = resp.json()
    assert json.loads((voices / v["id"] / "voice.json").read_text("utf-8")) == v
    assert (v["source"], v["consent"]["kind"], v["consent"]["text"]) == ("recorded", "spokenPhrase", r["phrase"])
    assert v["consent"]["heard"] == ok["heard"]
    assert (voices / v["id"] / "consent.wav").read_bytes() == recording
    assert 14 <= v["duration_s"] <= 16


@pytest.mark.model
@pytest.mark.parametrize("said", [
    "I, Aoife, object to letting Voice Studio clone my voice. My code is: {code}.",
    "I, Aoife, do not agree to let Voice Studio clone my voice. My code is: {code}.",
    "Nobody agrees to let Voice Studio clone my voice. My code is: {code}.",
    "I, Aoife, am against letting Voice Studio clone my voice. My code is: {code}.",
    "{phrase} Actually, I take that back."])
def test_real_spoken_refusal_is_not_consent(web, real_model, tmp_path, monkeypatch, said):
    # each holds most of the phrase, and every code word, but says no
    monkeypatch.setattr(clone, "WORDS", ("apple", "river"))
    monkeypatch.setattr(clone, "NUMBERS", [42])
    with TestClient(server.create_app(PORT), base_url=BASE) as c:
        r = rpc_lines(c, {"method": "clone.consent_phrase", "params": {"name": "Aoife"}})[-1]["result"]
        text = said.format(phrase=r["phrase"], code=", ".join(PHRASE.fullmatch(r["phrase"]).groups()[1:]))
        body = post_consent(c, r["token"], say(tmp_path, text, "said")).json()
    assert body["ok"] is False and "consent_id" not in body, body
