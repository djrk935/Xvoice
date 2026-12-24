# Studio Default

`studio-default.wav` is the reference clip of the built-in voice "Studio Default", used by Narrate when no library
voice is picked (`tts.synthesize(..., reference_wav=None)`). Every TTS backend clones it like any library voice, so the
3.2 GB `chatterbox-multilingual` model is never needed for it. It is not a person's voice and has no consent record;
it never appears in the Voice Library.

- Made once, on 2026-12-22, with chatterbox-tts 0.1.7 on the CPU and its built-in voice `conds.pt` from
  `ResembleAI/chatterbox` revision `5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18` (MIT), language `en`, default settings
  (exaggeration 0.5, cfg 0.5, temperature 0.8), `torch.manual_seed(2)`. chatterbox-tts applies its Perth watermark to
  everything it generates, so the clip carries it.
- Text: "Hello, and welcome to Voice Studio. I'm the default voice. Give me any text, pick one of twenty-three
  languages, and I'll read it aloud for you, calmly and clearly, right here on this computer."
- 24 kHz, mono, 16-bit PCM WAV, 9.8 s, 470 KB. Whisper large-v3-turbo heard every word (it wrote "23" for "twenty-three"; seeds 1
  and 3 did as well; seed 2 is the one closest to 10 s).

Command (from `engine/`, with the models installed):

```sh
HF_HUB_OFFLINE=1 VS_MODELS_DIR="$HOME/Library/Application Support/VoiceStudio/models" uv run python - <<'EOF'
import wave
import numpy as np
import torch
from voicestudio_engine import tts

TEXT = ("Hello, and welcome to Voice Studio. I'm the default voice. Give me any text, pick one of twenty-three "
        "languages, and I'll read it aloud for you, calmly and clearly, right here on this computer.")
model = tts._Torch().model  # loads from the models dir only
torch.manual_seed(2)
wav = model.generate(TEXT, language_id="en").squeeze(0).numpy()  # no reference: the built-in voice
with wave.open("voicestudio_engine/assets/studio-default.wav", "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(model.sr)
    w.writeframes((np.clip(wav, -1, 1) * 32767).round().astype("<i2").tobytes())
EOF
```

The same seed gives the same clip only with the same library versions and CPU.
