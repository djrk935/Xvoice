<a href="#get-started"><img src="docs/readme/hero.svg" width="100%" alt="Voice Studio: narrate, clone, design, dub and change voices on your Mac. Nothing leaves your machine."></a>

<p align="center">An AI voice studio that runs on your own Mac. No account, no cloud, no uploads.</p>

<p align="center">
  <a href="#what-you-can-do">What you can do</a> &nbsp;·&nbsp;
  <a href="#a-look-inside">A look inside</a> &nbsp;·&nbsp;
  <a href="#get-started">Get started</a> &nbsp;·&nbsp;
  <a href="#the-models">The models</a>
</p>

<p align="center">
  <a href="#what-you-can-do"><img src="docs/readme/tile-narrate.svg" width="50%" alt="Narrate: paste any text and hear it read aloud."></a><a href="#what-you-can-do"><img src="docs/readme/tile-clone.svg" width="50%" alt="Clone: a short recording of a voice, ready to use."></a><br>
  <a href="#what-you-can-do"><img src="docs/readme/tile-analyze.svg" width="50%" alt="Analyze and Clone: find every speaker in a file, then clone one."></a><a href="#what-you-can-do"><img src="docs/readme/tile-design.svg" width="50%" alt="Design: describe a voice that doesn't exist yet."></a><br>
  <a href="#what-you-can-do"><img src="docs/readme/tile-changer.svg" width="50%" alt="Voice Changer: speak, and hear it back in another voice."></a><a href="#what-you-can-do"><img src="docs/readme/tile-dub.svg" width="50%" alt="Dub: a video in one language, back in another."></a><br>
  <a href="#what-you-can-do"><img src="docs/readme/tile-dictate.svg" width="50%" alt="Dictate: talk instead of typing, in any app."></a><a href="#what-you-can-do"><img src="docs/readme/tile-transcribe.svg" width="50%" alt="Transcribe: audio or video to text, with timestamps."></a>
</p>

## What you can do

- **Narrate.** Paste text and hear it read aloud in any voice from your library, in 23 languages. Export WAV, MP3 or M4A.
- **Clone.** Name the voice, read one consent sentence aloud, then talk for 10 to 30 seconds. The voice goes into your library.
- **Analyze & Clone.** Drop in a video or audio file. Voice Studio separates the voices from music and noise, finds each speaker, and picks the cleanest 10 to 20 seconds of the one you want to clone.
- **Design.** Describe a voice, like "warm, older, calm and British", and get three to choose from.
- **Voice Changer.** Record yourself or drop in a file, pick a voice, and hear the same words, timing and delivery in that voice.
- **Dub.** Drop in a video and pick a language. Voice Studio translates what people say and gives each speaker new speech in their own voice, over the original background sound.
- **Dictate.** Talk, and your words appear as text. With the Mac app, hold Fn + Space in any app and it types where your cursor is.
- **Transcribe.** Turn audio or video into text with timestamps. Copy it, or export TXT, SRT or VTT.

## A look inside

<img src="docs/readme/screen-narrate.png" width="100%" alt="The Narrate page: text goes in, you pick a voice and a language, and each paragraph plays as soon as it's ready.">

<p align="center">
  <img src="docs/readme/screen-design.png" width="49%" alt="The Design page: describe a voice and get three to choose from."> <img src="docs/readme/screen-dub.png" width="49%" alt="The Dub page: drop in a video, pick a language, and get it back translated in each speaker's own voice.">
  <img src="docs/readme/screen-changer.png" width="49%" alt="The Voice Changer page: record or drop in a file, then pick the voice to hear it in."> <img src="docs/readme/screen-models.png" width="49%" alt="The Models page: each model with what it's for, its size and its licence, downloaded once.">
</p>

## Get started

You need a Mac with Apple silicon (M1 or newer). 16 GB of memory or more works best.

```bash
brew install uv ffmpeg
git clone https://github.com/djrk935/Xvoice.git
cd Xvoice/engine
uv run voicestudio
```

The first run sets up the engine, which takes a few minutes. Then Voice Studio opens in your browser at http://127.0.0.1:8765.

Open **Models** and download what you need. Each page tells you which models it uses, so you only get those. All ten together take about 19 GB. After that, everything works offline.

## The Mac app

There's also a native Mac app. It shows the same studio in its own window, lives in your menu bar, and brings Dictate to every app: hold Fn + Space, talk, and let go.

The app starts the engine from this folder, so run the steps above once first. Then, with Xcode installed, from the `Xvoice` folder:

```bash
brew install xcodegen
cd mac
./build.sh
```

You'll find the app at `mac/build/Voice Studio.app`. It needs macOS 15 or newer. It asks to use the microphone, and when you set up Dictate in any app, it asks for Accessibility so it can notice the shortcut and type for you.

## How it works

The page you use is a small website served by your own Mac. Behind it, a Python engine runs the AI models on your Mac's chip. The engine only listens on your machine, so nothing you record, type or make goes anywhere else.

<img src="docs/readme/how.svg" width="100%" alt="How it works: the browser or the Mac app talks to the engine at 127.0.0.1, and the engine runs the AI models and keeps your files on your disk. All three stay inside your Mac.">

Your voices and recordings are kept in `~/Library/Application Support/VoiceStudio`.

## The models

All of them are open models, downloaded once from the **Models** page.

| Model | What it does | Size | Licence |
|---|---|---|---|
| Whisper Large v3 Turbo | Speech to text: Transcribe, Dictate, Clone, Analyze & Clone, Dub | 1.6&nbsp;GB | MIT |
| Chatterbox Multilingual | Speech in any voice: Narrate, Voice Changer, Dub | 2.8&nbsp;GB | MIT |
| Chatterbox speech tokenizer | Works with Chatterbox | 0.5&nbsp;GB | Apache 2.0 |
| Chatterbox, high quality (optional) | Slower, higher-quality speech for some languages | 3.2&nbsp;GB | MIT |
| Kim Mel-RoFormer | Separates voices from music and noise | 0.5&nbsp;GB | Unclear, see below |
| Nemotron-3 Diarization | Finds who speaks when | 0.2&nbsp;GB | OpenMDW 1.1 |
| CAM++ | Checks that two clips are the same speaker | 30&nbsp;MB | Apache 2.0 |
| Qwen3-TTS VoiceDesign | Voices from a description, in its 10 languages | 3.1&nbsp;GB | Apache 2.0 |
| VoxCPM2 | Voices from a description, in the other languages | 3.2&nbsp;GB | Apache 2.0 |
| Hy-MT3 1.8B | Translation for Dub | 3.6&nbsp;GB | Apache 2.0 |

The voice separator's licence is unclear: its MLX conversion says MIT, the original weights were later tagged GPL-3.0, and its training data was for non-commercial use. Check it yourself before you use it for anything beyond personal projects.

## Good to know

- **It's private.** No account and no cloud. Your audio, text and voices stay on your Mac.
- **Only clone voices you own or have permission to use.** Clone asks you to read a consent sentence aloud first, and checks that you did.
- **AI speech is labelled.** Exported files are tagged "AI-generated by Voice Studio", and Narrate and the Voice Changer also hide an inaudible watermark in the speech they make.
- **23 languages:** Arabic, Chinese, Danish, Dutch, English, Finnish, French, German, Greek, Hebrew, Hindi, Italian, Japanese, Korean, Malay, Norwegian, Polish, Portuguese, Russian, Spanish, Swahili, Swedish and Turkish.
- **It's a personal project.** I built it for myself first, so expect rough edges. The Mac app is the newest part.

## 🛠 Tech Stack
**Engine:** Python, FastAPI, MLX (mlx-audio, mlx-whisper), PyTorch, sherpa-onnx, ffmpeg  
**Models:** Whisper, Chatterbox, Qwen3-TTS, VoxCPM2, Hy-MT3, Mel-RoFormer, Nemotron, CAM++  
**Interface:** HTML, CSS and plain JavaScript  
**Mac app:** Swift, SwiftUI, WebKit, XcodeGen  
**Tools:** uv, pytest, Git, Xcode

## Licence

The code is under the [MIT licence](LICENSE). The models aren't part of this repo, and each keeps its own licence, listed in [The models](#the-models).
