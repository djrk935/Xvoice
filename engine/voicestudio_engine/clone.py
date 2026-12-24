"""Clone (record): spoken consent. The page shows a phrase with random code words, the person reads it aloud, and
Whisper must hear it before a recorded voice may be saved. A soft safeguard, not anti-spoofing (spec §7): the random
words stop a recording made before the phrase was issued."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from difflib import SequenceMatcher

from .library import _clean_name
from .rpc import RpcError, register

TTL = 600  # seconds a phrase stays good
# The pauses (":" and ",") keep a reader, and so Whisper, from running the code into one word ("PastorJelly74")
TEMPLATE = "I, {name}, agree to let Voice Studio clone my voice. My code is: {code}."
# Common words with one spelling: no homophones (flour/flower, ladder/latter), compounds Whisper may split (teapot),
# UK/US spellings, number words, negations or words of the template; less the 19 Whisper missed in a sweep of the
# list read by four macOS voices (US, UK, Australian, Indian English). A second sweep missed 6 phrases in 376.
WORDS = tuple("""
apple avocado badger balloon bamboo banana banjo basket beaver biscuit blanket blossom bottle bracelet bubble bucket
buffalo butter button cabbage cabin cactus camel camera canal candle canyon carpet castle cherry chicken chimney
cinnamon circus coconut coffee comet cookie copper cotton crayon cricket crystal cucumber cushion dancer diamond
dinner dinosaur dolphin donkey dragon eagle elbow engine festival fiddle flamingo forest fossil galaxy garden garlic
giraffe glacier goblin gravel guitar hamster harvest helmet hockey island jacket jaguar jelly jungle kangaroo
kitchen kitten lagoon lantern lemon leopard lizard lobster magnet mango marble meadow melon meteor mirror mitten
monkey mountain muffin museum napkin needle noodle nutmeg ocean octopus onion orange orchard ostrich oven oyster
paddle panda parsley pasta peacock peanut pebble pelican penguin pencil piano pickle pillow pirate planet pocket
porcupine potato pretzel puddle pumpkin puppy puzzle pyramid rabbit radio radish rainbow ribbon river robot rocket
saddle salad sandwich satellite shovel silver skeleton spaghetti spider spinach squirrel statue sugar summit sweater
tambourine tangerine temple thunder ticket tiger toaster tomato tornado tractor trombone trumpet tulip tunnel turtle
umbrella unicorn valley vanilla village violin volcano waffle wagon walnut walrus whistle window wizard yellow zebra
zipper
""".split())
NUMBERS = [n for n in range(21, 100) if n % 10]  # said as two words ("forty-two"): no thirteen/thirty pairs
NUMBER_WORDS = dict(zip("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                        "sixteen seventeen eighteen nineteen".split(), range(1, 20)))
NUMBER_WORDS |= dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
# What may be said before "I" or after the number ("Um, okay.", "Is that right? Did that work?"): none of them
# can make the phrase a refusal
FILLERS = set("um uh er erm hmm mm ah oh okay ok so alright right well yes yeah is that it did work thank thanks you"
              .split())
# Never part of a misheard name, unless the name as issued holds it ("I, Never Nobody, agree"); and any "...n't"
REFUSALS = set("no not never nope nobody none neither nor cannot dont hardly barely scarcely seldom rarely disagree "
               "refuse decline object forbid deny against oppose reject withdraw revoke".split())
_KEY = secrets.token_bytes(32)  # per process: a restart invalidates every phrase issued before it
_lock = threading.Lock()
_spent = {}  # signature of every token already tried -> when it expires
_consents = {}  # consent_id -> (when it expires, consent record, consent recording)
clock = time.time  # tests move it


def _phrase(name, code):
    return TEMPLATE.format(name=name, code=", ".join(code))


def _sign(body):
    return hmac.new(_KEY, body.encode(), hashlib.sha256).hexdigest()


@register("clone.consent_phrase")
def consent_phrase(params, emit):
    name = " ".join(_clean_name(params.get("name")).split())
    rng = secrets.SystemRandom()
    while True:  # each part must be heard: never one the rest of the phrase says ("River", "kitten, mitten")
        code = [*rng.sample(WORDS, 2), str(rng.choice(NUMBERS))]
        if not any(_found(c, "".join(_words(_phrase(name, [x for x in code if x != c])))) for c in code):
            break
    body = base64.urlsafe_b64encode(json.dumps([name, code, clock() + TTL]).encode()).decode().rstrip("=")
    return {"phrase": _phrase(name, code), "token": f"{body}.{_sign(body)}"}


def _open(token):
    """(signature, name, code, expiry) of a token this process issued and nobody has tried yet;
    RpcError bad_token or expired otherwise."""
    body, _, sig = token.rpartition(".") if isinstance(token, str) else ("", "", "")
    if not (body and hmac.compare_digest(sig.encode(), _sign(body).encode())) or sig in _spent:
        raise RpcError("bad_token", "That consent phrase isn't valid. Read the new one.")
    name, code, expires = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    if clock() > expires:
        raise RpcError("expired", "That consent phrase has expired. Read the new one.")
    return sig, name, code, expires


def check(token):
    """The phrase `token` was issued for."""
    _, name, code, _ = _open(token)
    return _phrase(name, code)


def _words(text):
    """Lower-case words, numbers as digits: "Forty-two", "forty two" and "42" are all "42". Whisper may write a code
    as one word ("CherryThunder32"), so it is split where case or digits change."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[^\W\d])(?=\d)|(?<=\d)(?=[^\W\d])", " ", text)
    words = []
    for w in re.findall(r"\w+(?:'\w+)*", text.lower().replace("’", "'").replace("-", " ")):
        n = NUMBER_WORDS.get(w, 0)
        if 0 < n < 10 and words and NUMBER_WORDS.get(words[-1], 0) >= 20:  # "forty" "two"
            words[-1] = str(NUMBER_WORDS[words[-1]] + n)
        else:
            words.append(w)
    return [str(NUMBER_WORDS.get(w, w)) for w in words]


def _found(word, joined):
    """Whether `word` is in `joined`, or a spelling of it 80% alike: Whisper spells a code it runs together by sound
    ("PastorJelly74" for "pasta, jelly, 74")."""
    return word in joined or any(SequenceMatcher(None, word, joined[i:i + n]).ratio() >= 0.8
                                 for n in range(len(word) - 2, len(word) + 3) for i in range(len(joined) - n + 1))


def _alike(word, other):
    return SequenceMatcher(None, word, other).ratio() >= 0.8  # Whisper's spelling: "agreed", "clones"


def _said(name, code, heard):
    """Whether `heard` says the phrase, word for word and in order. Whisper may misspell the name or make it one word
    longer ("Ee-fa" for "Aoife"), lose two other words, spell the code by sound or run it together, and "um", "okay"
    or "is that right" may come before or after. Nothing else may be added or changed: a sentence holding most of
    the phrase may still refuse it ("I, Bob, do not agree", "I object to letting ...", "... I take that back")."""
    words = _words(heard)
    while words and words[0] in FILLERS:
        words.pop(0)
    while words and words[-1] in FILLERS:
        words.pop()
    if words[:1] != ["i"] or words[-1] != code[2]:  # "Nobody agrees ...", "... 58. No."
        return False
    named = _words(name)
    for j in range(1, min(len(words), len(named) + 3)):  # "agree" after the name, as heard
        slot = words[1:j]
        if (_alike(words[j], "agree") and (slot == named or not any(w in REFUSALS or w.endswith("n't") for w in slot))
                and _rest(words[j + 1:-1], code)):
            return True
    return False


def _rest(words, code, t=2, lost=0):
    """Whether `words` are the phrase's words from the t-th on (after "I <name> agree"), in order, two of them at most
    lost, then the code words: every word heard holds one, and both are heard."""
    template = _words(TEMPLATE.format(name="", code=""))
    if t == len(template):
        return bool(words) and all(any(_found(c, w) for c in code[:2]) for w in words) and all(
            _found(c, "".join(words)) for c in code[:2])
    return bool(words) and _alike(words[0], template[t]) and _rest(words[1:], code, t + 1, lost) or (
        lost < 2 and _rest(words, code, t + 1, lost + 1))


def accept(token, heard, recording):
    """Uses up `token`. If `heard` says its phrase: a consent_id, good for one saved voice within TTL; else None."""
    with _lock:
        sig, name, code, expires = _open(token)
        now = clock()
        for s in [s for s, t in _spent.items() if t < now]:
            del _spent[s]
        for c in [c for c, v in _consents.items() if v[0] < now]:
            del _consents[c]
        _spent[sig] = expires
        if not _said(name, code, heard):
            return None
        cid = str(uuid.uuid4())
        _consents[cid] = (now + TTL, {"kind": "spokenPhrase", "text": _phrase(name, code), "heard": heard,
                                      "date": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
                          recording)
        return cid


@contextmanager
def consent(consent_id):
    """(record, recording) of a consent from accept(). Used up unless the with-block refuses the save (RpcError):
    after a crash or a cancel the voice may already be saved, so it fails closed."""
    with _lock:
        held = _consents.pop(consent_id, None) if isinstance(consent_id, str) else None
    if held is None or clock() > held[0]:
        raise RpcError("consent_required", "Read the consent phrase aloud first.")
    try:
        yield held[1:]
    except RpcError:
        with _lock:
            _consents[consent_id] = held  # nothing saved: the save can be tried again
        raise
