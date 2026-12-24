"""Round-trip quality sweep for the TTS backends, one row per Chatterbox language.

For each language: synthesize two sentences in a cloned voice, transcribe the audio with Whisper,
and score the transcript against the input text (word error rate; character error rate for zh/ja).
The result decides tts.ROUTING (see docs/tts-language-quality.md).

Usage (needs mlx-audio, chatterbox-tts, mlx-whisper, soundfile):
  python scripts/tts_language_sweep.py --models "<VS_MODELS_DIR>" --mlx-ckpt "<chatterbox-mlx-v3 dir>" \
      --ref speech.wav --out ../docs/tts-language-quality.md
"""
import argparse
import gc
import json
import os
import time
import unicodedata
from pathlib import Path

import numpy as np
import soundfile as sf

SENTENCES = {
    "ar": ["مرحبا بكم في استوديو الصوت. كل ما تسمعونه تم إنشاؤه على هذا الجهاز.",
           "الطقس جميل اليوم، ونريد أن نذهب إلى الحديقة."],
    "da": ["Velkommen til stemmestudiet. Alt, hvad du hører, er lavet på denne computer.",
           "Vejret er dejligt i dag, så vi går en tur i parken."],
    "de": ["Willkommen im Sprachstudio. Alles, was du hörst, wurde auf diesem Computer erzeugt.",
           "Das Wetter ist heute schön, deshalb gehen wir in den Park."],
    "el": ["Καλώς ήρθατε στο στούντιο φωνής. Όλα όσα ακούτε δημιουργήθηκαν σε αυτόν τον υπολογιστή.",
           "Ο καιρός είναι ωραίος σήμερα, γι' αυτό πάμε μια βόλτα στο πάρκο."],
    "en": ["Welcome to the voice studio. Everything you hear was generated on this computer.",
           "The weather is lovely today, so we are going for a walk in the park."],
    "es": ["Bienvenidos al estudio de voz. Todo lo que escuchas se generó en este ordenador.",
           "Hoy hace buen tiempo, así que vamos a dar un paseo por el parque."],
    "fi": ["Tervetuloa äänistudioon. Kaikki mitä kuulet, on luotu tällä tietokoneella.",
           "Tänään on kaunis sää, joten lähdemme kävelylle puistoon."],
    "fr": ["Bienvenue dans le studio de voix. Tout ce que vous entendez a été créé sur cet ordinateur.",
           "Il fait beau aujourd'hui, alors nous allons nous promener dans le parc."],
    "he": ["ברוכים הבאים לאולפן הקול. כל מה שאתם שומעים נוצר במחשב הזה.",
           "מזג האוויר יפה היום, אז אנחנו יוצאים לטייל בפארק."],
    "hi": ["आवाज़ स्टूडियो में आपका स्वागत है। आप जो कुछ भी सुन रहे हैं, वह इसी कंप्यूटर पर बनाया गया है।",
           "आज मौसम बहुत अच्छा है, इसलिए हम पार्क में घूमने जा रहे हैं।"],
    "it": ["Benvenuti nello studio vocale. Tutto ciò che sentite è stato creato su questo computer.",
           "Oggi il tempo è bello, quindi andiamo a fare una passeggiata nel parco."],
    "ja": ["音声スタジオへようこそ。聞こえる音声はすべてこのコンピューターで作られました。",
           "今日は天気がいいので、公園を散歩しに行きます。"],
    "ko": ["음성 스튜디오에 오신 것을 환영합니다. 들리는 모든 소리는 이 컴퓨터에서 만들어졌습니다.",
           "오늘은 날씨가 좋아서 공원에 산책하러 갑니다."],
    "ms": ["Selamat datang ke studio suara. Semua yang anda dengar dihasilkan di komputer ini.",
           "Cuaca hari ini sangat baik, jadi kami pergi berjalan-jalan di taman."],
    "nl": ["Welkom in de stemstudio. Alles wat je hoort, is op deze computer gemaakt.",
           "Het weer is vandaag mooi, dus we gaan een wandeling maken in het park."],
    "no": ["Velkommen til stemmestudioet. Alt du hører, er laget på denne datamaskinen.",
           "Været er fint i dag, så vi går en tur i parken."],
    "pl": ["Witamy w studiu głosu. Wszystko, co słyszysz, zostało stworzone na tym komputerze.",
           "Dzisiaj jest piękna pogoda, więc idziemy na spacer do parku."],
    "pt": ["Bem-vindo ao estúdio de voz. Tudo o que você ouve foi criado neste computador.",
           "O tempo está bonito hoje, então vamos passear no parque."],
    "ru": ["Добро пожаловать в голосовую студию. Всё, что вы слышите, создано на этом компьютере.",
           "Сегодня хорошая погода, поэтому мы идём гулять в парк."],
    "sv": ["Välkommen till röststudion. Allt du hör har skapats på den här datorn.",
           "Vädret är fint i dag, så vi tar en promenad i parken."],
    "sw": ["Karibu kwenye studio ya sauti. Kila kitu unachosikia kimetengenezwa kwenye kompyuta hii.",
           "Hali ya hewa ni nzuri leo, kwa hiyo tunakwenda kutembea kwenye bustani."],
    "tr": ["Ses stüdyosuna hoş geldiniz. Duyduğunuz her şey bu bilgisayarda oluşturuldu.",
           "Bugün hava çok güzel, bu yüzden parkta yürüyüşe çıkıyoruz."],
    "zh": ["欢迎来到语音工作室。你听到的一切都是在这台电脑上生成的。",
           "今天天气很好，所以我们去公园散步。"],
}
CHAR_LEVEL = {"zh", "ja"}  # no spaces between words: score characters
FAIL_ABOVE = 0.35


def normalize(text):
    text = unicodedata.normalize("NFKC", text).lower()
    text = "".join(" " if unicodedata.category(c)[0] in "PS" else c for c in text)
    return " ".join(text.split())


def error_rate(ref, hyp, lang):
    ref, hyp = normalize(ref), normalize(hyp)
    r, h = (list(ref.replace(" ", "")), list(hyp.replace(" ", ""))) if lang in CHAR_LEVEL else (ref.split(), hyp.split())
    d = list(range(len(h) + 1))
    for i, rt in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, ht in enumerate(h, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (rt != ht))
    return d[len(h)] / max(1, len(r))


MARGIN = 0.10  # torch is ~5x slower, so it must beat MLX by this much error


def hits(row, lang):
    return sum(d == lang for d in row["detected"])


def suspect(m, lang):
    # Word error after forcing the language can hide a wrong accent; a missed auto-detect exposes it.
    return m["error"] > FAIL_ABOVE or hits(m, lang) < len(m["detected"])


def torch_wins(m, t, lang):
    return t["error"] + MARGIN < m["error"] or (t["error"] <= m["error"] and hits(t, lang) > hits(m, lang))


def selfcheck():
    assert error_rate("Hello, world!", "hello world", "en") == 0
    assert error_rate("a b c d", "a x c", "en") == 0.5
    row = lambda e, *d: {"error": e, "detected": list(d)}  # noqa: E731
    assert not suspect(row(0.1, "sw", "sw"), "sw")
    assert suspect(row(0.1, "es", "sw"), "sw") and suspect(row(0.4, "sw", "sw"), "sw")
    assert torch_wins(row(0.5, "fi", "fi"), row(0.3, "fi", "fi"), "fi")       # clearly lower error
    assert not torch_wins(row(0.3, "sw", "sw"), row(0.25, "sw", "sw"), "sw")  # small gain: stay on the fast engine
    assert torch_wins(row(0.3, "es", "sw"), row(0.3, "sw", "sw"), "sw")       # same error, right accent


class MLXBackend:
    def __init__(self, ckpt, repetition_penalty):
        from mlx_audio.tts.models.chatterbox.chatterbox import Model
        self.model, self.rp, self.sr = Model.from_pretrained(ckpt), repetition_penalty, None
        self.sr = self.model.sample_rate

    def __call__(self, text, lang, ref):
        parts = self.model.generate(text, ref_audio=ref, lang_code=lang, exaggeration=0.5,
                                    repetition_penalty=self.rp, verbose=False)
        return np.concatenate([np.array(p.audio).reshape(-1) for p in parts])

    def close(self):
        import mlx.core as mx
        del self.model
        gc.collect()
        mx.clear_cache()


class TorchBackend:
    def __init__(self, ckpt):
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS
        self.model = ChatterboxMultilingualTTS.from_local(ckpt, "cpu")
        self.sr = self.model.sr

    def __call__(self, text, lang, ref):
        return self.model.generate(text, language_id=lang, audio_prompt_path=ref).squeeze(0).cpu().numpy()

    def close(self):
        del self.model
        gc.collect()


def transcribe(path, lang, whisper):
    import mlx_whisper
    prompt = "以下是普通话的句子。" if lang == "zh" else None  # keeps Whisper in simplified characters
    auto = mlx_whisper.transcribe(path, path_or_hf_repo=whisper, condition_on_previous_text=False)
    if auto["language"] == lang:
        return auto["language"], auto["text"]
    forced = mlx_whisper.transcribe(path, path_or_hf_repo=whisper, condition_on_previous_text=False,
                                    language=lang, initial_prompt=prompt)
    return auto["language"], forced["text"]


def run(backend, name, langs, ref, whisper, tmp):
    rows = {}
    for lang in langs:
        errs, audio_s, gen_s, heard, detected = [], 0.0, 0.0, [], []
        for i, text in enumerate(SENTENCES[lang]):
            t = time.time()
            audio = backend(text, lang, ref)
            gen_s += time.time() - t
            audio_s += len(audio) / backend.sr
            path = f"{tmp}/{name}-{lang}-{i}.wav"
            sf.write(path, audio, backend.sr)
            det, hyp = transcribe(path, lang, whisper)
            errs.append(error_rate(text, hyp, lang))
            heard.append(hyp.strip())
            detected.append(det)
        rows[lang] = {"error": round(float(np.mean(errs)), 3), "rtf": round(gen_s / max(audio_s, 1e-6), 2),
                      "detected": detected, "heard": heard}
        print(f"{name:8} {lang}: err {rows[lang]['error']:.2f} rtf {rows[lang]['rtf']:.2f} detected {detected}", flush=True)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, help="VS_MODELS_DIR with whisper-large-v3-turbo and chatterbox-multilingual")
    ap.add_argument("--mlx-ckpt", required=True)
    ap.add_argument("--ref", required=True, help="reference speech for the cloned voice")
    ap.add_argument("--out", required=True, help="markdown report path; a .json with full results is written next to it")
    ap.add_argument("--langs", default=",".join(SENTENCES))
    ap.add_argument("--tmp", default="/tmp/tts-sweep")
    ap.add_argument("--reuse", action="store_true", help="keep the results already in the .json next to --out; run only what is missing")
    a = ap.parse_args()
    selfcheck()
    os.makedirs(a.tmp, exist_ok=True)
    langs = a.langs.split(",")
    whisper = f"{a.models}/whisper-large-v3-turbo"
    jpath = Path(a.out).with_suffix(".json")
    results = json.loads(jpath.read_text())["results"] if a.reuse and jpath.exists() else {}

    def run_missing(key, make_backend, name, want):
        have = results.setdefault(key, {})
        todo = [lang for lang in want if lang not in have]
        if todo:
            b = make_backend()
            have.update(run(b, name, todo, a.ref, whisper, a.tmp))
            b.close()
        return have

    for rp in (1.2, 2.0):
        run_missing(f"mlx-rp{rp}", lambda: MLXBackend(a.mlx_ckpt, rp), f"mlx{rp}", langs)
    best_rp = min((1.2, 2.0), key=lambda rp: np.mean([results[f"mlx-rp{rp}"][lang]["error"] for lang in langs]))
    mlx = results[f"mlx-rp{best_rp}"]
    suspects = [lang for lang in langs if suspect(mlx[lang], lang)]
    torch = run_missing("torch", lambda: TorchBackend(f"{a.models}/chatterbox-multilingual"), "torch",
                        sorted(set(suspects) | {"en"}))
    routing = {lang: "torch" if lang in suspects and torch_wins(mlx[lang], torch[lang], lang) else "mlx"
               for lang in langs}
    jpath.write_text(json.dumps({"best_rp": best_rp, "routing": routing, "results": results}, ensure_ascii=False, indent=1))
    lines = ["# TTS language quality (round-trip sweep)", "",
             f"Generated by `engine/scripts/tts_language_sweep.py`. Two sentences per language in a voice cloned from an "
             f"English reference; Whisper large-v3-turbo transcribes the result; error = word error rate (character error "
             f"rate for zh/ja), after forcing Whisper to the target language when its auto-detection missed. MLX repetition "
             f"penalty chosen: **{best_rp}** (lower mean error). A language is *suspect* when its MLX error exceeds "
             f"{FAIL_ABOVE} or Whisper's auto-detection missed it on a sentence (forced decoding can hide a wrong accent); "
             f"suspects also run on the torch backend, which takes the language only if it wins clearly — error lower by "
             f"more than {MARGIN}, or no worse with more sentences recognised as the right language — because MLX is "
             f"about 5x faster. Speed = generation time ÷ audio length (lower is faster); measured on the machine that ran "
             f"the sweep, possibly while other work used the GPU.", "",
             "| Language | MLX rp1.2 | MLX rp2.0 | Whisper heard (MLX) | Torch (CPU) | Whisper heard (torch) | Speed MLX | "
             "Speed torch | Route |",
             "|---|---|---|---|---|---|---|---|---|"]
    for lang in langs:
        m, t, dash = mlx[lang], torch.get(lang), "—"
        cells = [lang, f"{results['mlx-rp1.2'][lang]['error']:.2f}", f"{results['mlx-rp2.0'][lang]['error']:.2f}",
                 ", ".join(m["detected"]), f"{t['error']:.2f}" if t else dash, ", ".join(t["detected"]) if t else dash,
                 f"{m['rtf']:.2f}", f"{t['rtf']:.2f}" if t else dash, f"**{routing[lang]}**"]
        lines.append("| " + " | ".join(cells) + " |")
    lines += ["", "```python", f"ROUTING = {json.dumps(routing)}", "```", ""]
    Path(a.out).write_text("\n".join(lines))
    print("ROUTING", routing)


if __name__ == "__main__":
    main()
