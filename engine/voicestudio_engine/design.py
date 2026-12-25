"""Design a voice: a description in words (and/or gender, age, pitch, pace) becomes 3 candidate voices reading the same
passage; the one the user keeps joins the library as its reference.wav, so it works wherever a cloned voice does.
Decisions: docs/plans/2026-12-23-voice-studio-m6-design.md.

A design = <VS_RENDERS_DIR>/designs/<uuid>/ holding job.json and candidate-1.wav ... candidate-3.wav (24 kHz), each
written as it finishes. The models are TTS backends (tts.DESIGN), so a design holds tts._lock while it runs: Narrate,
the Voice Changer and Analyze & Clone stages wait for it and it for them. The page polls design.get."""
import os
import shutil

import numpy as np

from . import analyze, jobs, library, models, stt, tts
from .rpc import RpcError, register

R24, R16, FRAME = tts.RATE, stt.RATE, stt.FRAME
MIN_S, MAX_S = 10, 30  # a library reference's bounds (library.import_voice)
MIN_PAUSE_S = 0.2
LUFS = -27  # as Analyze & Clone stores its picks
MAX_DESCRIPTION = 500
CANDIDATES = 3
CHOICES = {"gender": ("female", "male"), "age": ("young", "adult", "older"), "pitch": ("low", "medium", "high"),
           "pace": ("slow", "normal", "fast")}
WORDS = {"low": "low-pitched", "medium": "medium-pitched", "high": "high-pitched", "slow": "speaking slowly",
         "normal": "speaking at a normal pace", "fast": "speaking quickly"}
# Qwen3-TTS for its 10 languages (twice VoxCPM2's speed, 24 kHz, best Chinese scores), VoxCPM2 for the rest
ROUTING = {"ar": "voxcpm", "da": "voxcpm", "de": "qwen-design", "el": "voxcpm", "en": "qwen-design",
           "es": "qwen-design", "fi": "voxcpm", "fr": "qwen-design", "he": "voxcpm", "hi": "voxcpm",
           "it": "qwen-design", "ja": "qwen-design", "ko": "qwen-design", "ms": "voxcpm", "nl": "voxcpm",
           "no": "voxcpm", "pl": "voxcpm", "pt": "qwen-design", "ru": "qwen-design", "sv": "voxcpm", "sw": "voxcpm",
           "tr": "voxcpm", "zh": "qwen-design"}
# What every candidate reads: neutral, no names, 12-20 s of speech. Gendered languages keep the speaker out of the past
# tense, so any voice can say it.
PASSAGES = {
    "ar": "كان الصباح هادئًا، وقد توقف المطر الخفيف للتو. مشيتُ ببطء على ضفة النهر، أستمع إلى العصافير وخرير الماء. "
          "من الجميل أن نتوقف لحظة كهذه، لنتنفس بعمق ونستمتع بيومنا الجديد ببساطة.",
    "da": "Morgenen var stille, og den lette regn var lige holdt op. Jeg gik langsomt langs åen og lyttede til fuglene "
          "og til lyden af det rolige, rindende vand. Det er godt at tage sig et øjeblik som dette, til at trække "
          "vejret dybt, se sig omkring og bare nyde den nye dag.",
    "de": "Der Morgen war still, und der leichte Regen hatte gerade aufgehört. Ich ging langsam am Fluss entlang und "
          "hörte den Vögeln und dem Rauschen des Wassers zu. Es tut gut, sich einen solchen Moment zu nehmen, "
          "durchzuatmen und einfach den Tag zu genießen.",
    "el": "Το πρωί ήταν ήσυχο και η ψιλή βροχή μόλις είχε σταματήσει. Περπατούσα αργά δίπλα στο ποτάμι, ακούγοντας τα "
          "πουλιά και τον ήχο του νερού. Είναι ωραίο να κρατάμε μια τέτοια στιγμή, να παίρνουμε μια ανάσα και απλώς "
          "να απολαμβάνουμε τη μέρα.",
    "en": "The morning was quiet, and a light rain had just stopped. I walked slowly along the river, listening to the "
          "birds and the sound of the water. It is good to take a moment like this, to breathe and simply enjoy the "
          "day.",
    "es": "La mañana estaba tranquila y la lluvia ligera acababa de parar. Caminé despacio junto al río, escuchando a "
          "los pájaros y el murmullo del agua. Es bueno regalarse un momento así, para respirar hondo y simplemente "
          "disfrutar del día.",
    "fi": "Aamu oli hiljainen, ja kevyt sade oli juuri lakannut. Kävelin hitaasti joenrantaa pitkin ja kuuntelin "
          "lintujen laulua ja veden solinaa. On hyvä pysähtyä tällaiseen hetkeen, hengittää syvään ja yksinkertaisesti "
          "nauttia päivästä.",
    "fr": "La matinée était calme, et la petite pluie venait de cesser. J'ai marché lentement le long de la rivière, "
          "en écoutant les oiseaux et le bruit de l'eau. Ça fait du bien de prendre un moment comme celui-ci, pour "
          "respirer et profiter simplement de la journée.",
    "he": "הבוקר היה שקט, והגשם הקל בדיוק פסק. הלכתי לאט לאורך הנהר, והקשבתי לציפורים ולקול המים הזורמים. טוב לעצור "
          "לפעמים לרגע כזה, לנשום עמוק ופשוט ליהנות מהיום שמתחיל.",
    "hi": "सुबह शांत थी, और हल्की बारिश अभी-अभी रुकी थी। नदी के किनारे पक्षियों की चहचहाहट और बहते पानी की आवाज़ सुनाई "
          "दे रही थी। ऐसे पल में थोड़ा रुकना, गहरी साँस लेना और बस दिन का आनंद लेना अच्छा लगता है।",
    "it": "La mattina era tranquilla e la pioggia leggera era appena cessata. Ho camminato lentamente lungo il fiume, "
          "ascoltando gli uccelli e il rumore dell'acqua. È bello concedersi un momento come questo, per respirare e "
          "godersi semplicemente la giornata.",
    "ja": "静かな朝で、こさめがちょうどやんだところでした。川沿いをゆっくり歩きながら、鳥の声と水の音に耳を傾けました。"
          "こんなふうに少し立ち止まって深呼吸をし、ただ一日を楽しむのは、いいものです。",
    "ko": "조용한 아침이었고, 가랑비가 막 그쳤습니다. 강가를 천천히 걸으며 새소리와 물소리에 귀를 기울였습니다. 이렇게 "
          "잠시 멈춰 서서 숨을 고르고, 그저 하루를 즐기는 것도 참 좋은 일입니다.",
    "ms": "Pagi itu tenang, dan hujan renyai baru sahaja berhenti. Saya berjalan perlahan-lahan di tepi sungai sambil "
          "mendengar kicauan burung dan bunyi air. Elok juga kita berhenti seketika begini, menarik nafas dalam-dalam "
          "dan menikmati hari dengan tenang.",
    "nl": "De ochtend was stil en de lichte regen was net opgehouden. Ik liep langzaam langs de rivier en luisterde "
          "naar de vogels en het geluid van het water. Het is fijn om even zo'n moment te nemen, om diep adem te "
          "halen en gewoon van de dag te genieten.",
    "no": "Morgenen var stille, og det lette regnet hadde akkurat gitt seg. Jeg gikk sakte langs elva og lyttet til "
          "fuglene og lyden av vannet. Det er godt å ta seg et øyeblikk som dette, til å puste ut og bare nyte dagen.",
    "pl": "Poranek był cichy, a lekki deszcz właśnie przestał padać. Ścieżka wzdłuż rzeki była pusta, słychać było "
          "tylko śpiew ptaków i szum wody. Dobrze jest zatrzymać się na taką chwilę, odetchnąć głęboko i po prostu "
          "cieszyć się dniem.",
    "pt": "A manhã estava tranquila e a chuva fraca tinha acabado de parar. Caminhei devagar à beira do rio, ouvindo "
          "os pássaros e o som da água. É bom tirar um momento assim, para respirar fundo e simplesmente aproveitar o "
          "dia.",
    "ru": "Утро было тихим, и лёгкий дождь только что закончился. Тропинка у реки была пустой, и слышалось только "
          "пение птиц и тихий шум воды. Как хорошо иногда остановиться на минуту, глубоко вздохнуть и просто "
          "радоваться новому дню.",
    "sv": "Morgonen var stilla, och det lätta regnet hade precis upphört. Jag gick långsamt längs ån och lyssnade på "
          "fåglarna och ljudet av vattnet. Det är skönt att ta sig en stund som den här, att andas ut och bara njuta "
          "av dagen.",
    "sw": "Asubuhi ilikuwa tulivu, na mvua nyepesi ilikuwa imekatika punde tu. Nilitembea polepole kando ya mto, "
          "nikisikiliza ndege na sauti ya maji. Ni vizuri kupumzika kwa muda kama huu, kuvuta pumzi na kufurahia siku "
          "tu.",
    "tr": "Sabah sessizdi ve hafif yağmur az önce dinmişti. Nehir boyunca yavaşça yürüdüm, kuşları ve suyun sesini "
          "dinledim. Böyle bir anı kendine ayırmak, derin bir nefes almak ve sadece günün tadını çıkarmak güzel bir "
          "şey.",
    "zh": "清晨很安静，细雨刚刚停下。我沿着河边慢慢地走，听着鸟儿的叫声和潺潺的流水声。偶尔停下来，深深地吸一口气，"
          "简单地享受这一天，是一件很美好的事。",
}
_jobs = jobs.Jobs("designs", "job.json", "design", not_found="No such design.",
                  interrupted="Voice Studio was closed while this ran. Generate again.",
                  lost=tuple(f"candidate-{n}.tmp.wav" for n in range(1, CANDIDATES + 1)),
                  busy="These voices are still being generated.",
                  # looked up when called; a cancelled take held its model's buffers until the except ended
                  after=lambda: analyze._free_mlx())
new_folder, trash_old = _jobs.new_folder, _jobs.trash_old


def describe(params):
    """(text, choices, instruction): the description as written (trimmed), the choices made ("Any" or nothing leaves
    one out), and what the model is told: the text, then the choices as words ("A female voice, older, low-pitched,
    speaking slowly.")."""
    text = params.get("description")
    text = text.strip() if isinstance(text, str) else ""
    if len(text) > MAX_DESCRIPTION:
        raise RpcError("description_too_long", f"Use a description of {MAX_DESCRIPTION} characters or fewer.")
    chosen = {}
    for key, allowed in CHOICES.items():
        value = params.get(key)
        if value in (None, "", "any", "Any"):
            continue
        if value not in allowed:
            raise RpcError("bad_params", f"{key.capitalize()} must be Any, {', '.join(allowed)}.")
        chosen[key] = value
    if not text and not chosen:
        raise RpcError("description_required", "Describe the voice, or choose a gender, age, pitch or pace.")
    if not chosen:
        return text, chosen, text
    words = [WORDS.get(chosen[k], chosen[k]) for k in ("age", "pitch", "pace") if k in chosen]
    sentence = f"A {chosen['gender'] + ' ' if 'gender' in chosen else ''}voice" + "".join(f", {w}" for w in words) + "."
    if text and text[-1] not in ".!?。！？…":
        return text, chosen, f"{text}. {sentence}"
    return text, chosen, f"{text} {sentence}".lstrip()


def _cancelled():
    return RpcError("cancelled", "Design cancelled.")


def _turn(cancelled, waiting):
    """tts._lock (one model job at a time) for the block, as tts.turn waits for it."""
    return tts.turn("design", cancelled, waiting, _cancelled)


# --- one candidate ----------------------------------------------------------------------------------------------

def _candidate(backend, instruction, language, seed):
    """One voice (`seed`) reading the passage: 24 kHz, levelled to LUFS. Under MIN_S it reads the passage twice
    instead (once); over MAX_S it is cut at a pause."""
    import mlx.core as mx
    from mlx_audio.utils import resample_audio
    passage = PASSAGES[language]
    for text in (passage, f"{passage} {passage}"):
        mx.random.seed(seed)
        y, rate = backend.generate(text, instruction, language)
        y = np.asarray(y if rate == R24 else resample_audio(y, rate, R24), np.float32)
        if len(y) >= MIN_S * R24:
            break
    if len(y) > MAX_S * R24:
        y = _cut(y)
    loudness = analyze._lufs(y, R24)
    return np.clip(y * 10 ** ((LUFS - loudness) / 20), -1, 1).astype(np.float32) if loudness > -90 else y


def _cut(y):
    """y (24 kHz, over MAX_S) up to the middle of its last pause (a non-speech run of MIN_PAUSE_S or more) between
    MIN_S and MAX_S, as stt._speech hears it; up to MAX_S if there is none, faded out so it doesn't click."""
    from mlx_audio.utils import resample_audio
    x16 = np.asarray(resample_audio(y, R24, R16), np.float32)
    loudness = analyze._lufs(x16, R16)
    # levelled first: the gate's floor is absolute, and a quiet take reads as silent otherwise
    speech, _ = stt._speech((x16 * 10 ** ((-23 - loudness) / 20) if loudness > -90 else x16).astype(np.float32))
    edges = np.flatnonzero(np.diff(np.concatenate([[1], speech.astype(np.int8), [1]])))  # [first, end) of each pause
    end = MAX_S * R24
    for a, b in reversed(list(zip(edges[::2], edges[1::2]))):
        middle = (a + b) * FRAME // 2 * R24 // R16
        if (b - a) * FRAME >= MIN_PAUSE_S * R16 and MIN_S * R24 <= middle <= MAX_S * R24:
            end = middle
            break
    y = y[:end].copy()
    y[-R24 // 100:] *= np.linspace(1, 0, R24 // 100, dtype=np.float32)
    return y


# --- the job ------------------------------------------------------------------------------------------------------

def _work(folder, cancel, job):
    import soundfile as sf
    cancelled = cancel.is_set
    _jobs.update(folder, status="running")
    base, candidates = int(folder.name[:8], 16), []  # a new job, new voices: "Generate again" is a new job
    with _turn(cancelled, lambda message: _jobs.update(folder, waiting=message)), analyze._no_cache():
        for n in range(1, CANDIDATES + 1):
            if cancelled():
                raise _cancelled()
            y = _candidate(tts._backend(ROUTING[job["language"]]), job["instruction"], job["language"], base + n)
            tmp = folder / f"candidate-{n}.tmp.wav"
            sf.write(str(tmp), y, R24, subtype="PCM_16")
            os.replace(tmp, folder / f"candidate-{n}.wav")  # a player never reads half a file
            candidates.append({"n": n, "duration_s": round(len(y) / R24, 3)})
            _jobs.update(folder, candidates=candidates, progress=round(n / CANDIDATES, 4))
    _jobs.update(folder, status="done")


@register("design.create")
def create(params, emit):
    text, chosen, instruction = describe(params)
    language = params.get("language")
    if not isinstance(language, str) or language not in ROUTING:
        raise RpcError("bad_language", f"Unknown language: {language!r}")
    model = tts.DESIGN[ROUTING[language]]
    if not models._installed(model):
        raise RpcError("model_missing", f"Download {models.MANIFEST[model].name} in Models first.")
    folder = new_folder()
    job = {"id": folder.name, "created_at": jobs.now(), "status": "queued", "progress": 0.0, "waiting": None,
           "description": text, **{k: chosen.get(k) for k in CHOICES}, "instruction": instruction,
           "language": language, "model": model, "candidates": []}
    try:
        return {"id": _jobs.start(folder, job, lambda f, cancel: _work(f, cancel, job))}
    except BaseException:  # e.g. the disk is full
        shutil.rmtree(folder, ignore_errors=True)
        raise


@register("design.get")
def get(params, emit):
    return _jobs.find(params.get("id"))[1]


@register("design.cancel")
def cancel(params, emit):
    _jobs.cancel(params.get("id"))
    return {}


@register("design.delete")
def delete(params, emit):
    _jobs.delete(params.get("id"))
    return {}


def candidate_path(did, n):
    """candidate-<n>.wav of a design once written; n = 1..3, as a number or its digit (from a URL)."""
    folder, _ = _jobs.find(did)
    path = folder / f"candidate-{n}.wav"
    if isinstance(n, bool) or str(n) not in {str(k) for k in range(1, CANDIDATES + 1)} or not path.is_file():
        raise RpcError("not_found", "That voice isn't ready.")
    return path


@register("design.save")
def save(params, emit):
    """A candidate into the library as a designed voice: a designed voice is nobody's, so its record says how it was
    made instead of who agreed. Languages default to the one it was generated in."""
    path = candidate_path(params.get("id"), params.get("n"))
    job = _jobs.find(params.get("id"))[1]
    languages = params.get("languages") or [job["language"]]
    if not isinstance(languages, list) or not all(isinstance(c, str) and c in tts.LANGUAGES for c in languages):
        raise RpcError("bad_language", f"Unknown language in {languages!r}")
    record = {"kind": "designed", "description": job["instruction"], "model": job["model"], "date": jobs.now()}
    return library.import_voice(path, params.get("name"), list(dict.fromkeys(languages)), record, source="designed")
