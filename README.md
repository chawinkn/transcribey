<div align="center">

# Transcribey

**Turn multi-track, single-speaker, or shared-microphone audio into an accurate, speaker-labelled, reviewable transcript, entirely on your own computer.**

[Overview](#overview) • [Features](#features) • [Getting started](#getting-started) • [Usage](#usage) • [Choosing a model](#choosing-a-model) • [Development](#development) • [Troubleshooting](#troubleshooting)

</div>

## Overview

Transcribey transcribes multi-track, single-speaker, or shared-microphone audio using [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and merges the output in time order, or keeps separate conversations apart. By default, each audio file is one speaker. If several people share a file, optional speaker splitting finds who speaks when. A browser review screen lets you listen and edit line by line. Supports Craig multi-track Discord `.zip` exports and standalone audio files.

> [!NOTE]
> Everything runs locally on your computer. Audio, transcripts, and models never leave your machine. Not affiliated with Craig or OpenAI.

### Language support

Tuned for **Thai and English**, including mixed speech:
- Optional Thai models are tuned for Thai speech.
- Line segmentation respects Thai script (no spaces between words).
- Characters outside Thai and Latin alphabets are flagged as unsure.
- Other languages run through **Detect automatically** (untested; non-Latin and non-Thai scripts are marked unsure).

## Features

- **Multi-track input**: Craig `.zip` archives or individual audio files (FLAC, WAV, MP3, OGG, Opus, M4A). One track per speaker by default.
- **Separate conversations**: Keep several calls or interviews apart in one project, each with its own transcript.
- **Speaker splitting** (optional): Separates up to eight speakers in one file, on your computer. Name them, merge them, or move a single line to another speaker.
- **Local transcription**: Whisper models (`small` to `large-v3`) running on NVIDIA GPUs (CUDA 12) with automatic CPU fallback.
- **Downloads from the page**: Get or delete speech models and speaker splitting, without a terminal.
- **Thai and English tuned**: Optimized segmentation and vocabulary hints for mixed speech.
- **In-browser review**:
  - Floating player with speed controls, looping, and auto-advance.
  - Shortcuts: `Alt+Enter` to mark reviewed and advance; `Alt+↓` to jump to unsure lines or missed speech.
  - Filters: **all**, **unsure**, **not reviewed**, and **TH/EN**.
  - In-page search and replace.
- **Safe editing**: Automatic saving to disk, confirmation before closing with unsaved edits, and non-destructive re-runs.
- **Export formats**: Export to `.txt`, `.srt` subtitles, or `.json`.

## Getting started

Install the Windows app, run Transcribey via Docker (bundles `large-v3`), or run it with Python directly. After it starts, you download speech models and speaker splitting from the page.

### Option 1: Windows app

The app runs in its own window. It doesn't need Python, Docker, a browser tab, a terminal, or administrator rights. It needs 64-bit Windows with Microsoft Edge WebView2, which most computers already have.

1. On the [Releases page](https://github.com/chawinkn/transcribey/releases), find the newest `Transcribey-<version>-windows-x64-setup.exe`, and download it. If the page has no such file, the Windows app has no public release: use [Docker](#option-2-docker) or Python instead.
2. Run the file. The installer isn't signed, so Windows SmartScreen can show **Windows protected your PC**, which means that Windows doesn't know the publisher. If you downloaded the file from the Releases page, click **More info**, and then click **Run anyway**.
3. Open **Transcribey** from the Start menu.

Your recordings, transcripts, models, and NVIDIA files are in `%LOCALAPPDATA%\Transcribey`. Uninstalling Transcribey keeps this folder. To delete your data too, delete the folder after you uninstall: paste `%LOCALAPPDATA%` into the File Explorer address bar, and then delete `Transcribey`.

The setup file holds nothing from NVIDIA, so the app first uses the processor. If you have an NVIDIA graphics card, you can add the card's files:

1. In step 2, below **Use**, click **Download NVIDIA files**. The download is 0.6 GB, takes 0.8 GB of disk space, and needs 1.5 GB free while it installs.
2. Start a transcription. You don't need to restart the app.

The page offers the files only for a card with compute capability 7.0 or later (GeForce GTX 16 series, RTX 20 series, or newer), at least 2 GB of graphics memory, and driver 528.33 or later. With less than 5.5 GB of graphics memory, the large models (Large v3, Typhoon, and Pathumma) don't fit, so the app starts with Whisper Small. The files are [NVIDIA's cuBLAS package](https://pypi.org/project/nvidia-cublas-cu12/), under [NVIDIA's license](https://docs.nvidia.com/cuda/eula/index.html). To delete them, click the trash icon below **Use**.

The app has no password. While it runs, other people who are signed in to the same computer can open its address, and they can read, change, and delete your recordings and transcripts.

### Option 2: Docker

Prerequisites: [Docker](https://docs.docker.com/get-docker/), plus an NVIDIA GPU with the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html) for GPU acceleration.

```bash
# Build the image (omit --build-arg GPU=1 for CPU only)
docker build --build-arg GPU=1 -t transcribey .

# Run the container (omit --gpus all on CPU-only machines)
docker run --init --rm --gpus all -p 127.0.0.1:8765:8765 -v transcribey_data:/data transcribey
```

Open http://127.0.0.1:8765. Transcripts persist in the `transcribey_data` volume.

> [!IMPORTANT]
> Keep `127.0.0.1:` in `-p`. The server has no authentication; exposing it to other interfaces lets anyone on your network access your transcripts.

### Option 3: Python

Prerequisites: [Python](https://www.python.org/downloads/) 3.9+ (and CUDA 12 drivers for NVIDIA GPU acceleration).

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install .
pip install ".[gpu]"             # optional, for NVIDIA GPUs
transcribey                      # or: python -m transcribey
```

The browser opens at http://127.0.0.1:8765. Work is saved to `transcribey_work/`.

| Flag | Default | Description |
|---|---|---|
| `--port` | `8765` | Port to listen on |
| `--host` | `127.0.0.1` | Address to listen on |
| `--data` | `transcribey_work` | Data folder for audio copies and project files |
| `--no-browser` | | Do not open the browser automatically |

## Usage

1. **Add your recording.** Drop in a Craig `.zip` or audio tracks. Under **Who speaks**, set each recording:
   - One person (default): the whole file is one speaker. Pick the same speaker for several recordings, or **A new person** if the recording shares a speaker and needs its own.
   - **Several people: split automatically**: needs [speaker splitting](#installing-speaker-splitting).

   With two or more recordings, choose what they are:
   - **One conversation** (default): recorded at the same time, for example one file per person. Lines merge by time.
   - **Separate conversations**: for example, two phone calls. Each recording keeps its own transcript.

   ![Add your recording](docs/images/add-recording.png)

2. **Make the transcript.**
   - Under **Speech model**, click **Download** on a model, or **Use** on one that you have. See [Choosing a model](#choosing-a-model).
   - Pick the language and device, then click **Start transcribing**.
   - Optionally add vocabulary hints to guide spelling for names and technical terms. OpenThai and Pathumma use only the first 100 characters, and Typhoon does not use the list.
   - Progress, estimated remaining time, and recent lines stream live.

   ![Make the transcript](docs/images/make-transcript.png)

3. **Check and fix.**
   - Under **Speakers**, click ▶ to play a sample, then name each speaker. A split recording starts with **Speaker 1**, **Speaker 2**, and so on.
   - If two speakers are the same person, choose **Same person as…**, or type the other speaker's name, and confirm the merge.
   - Open **Transcript lines** once transcription finishes.
   - To move one line, choose another speaker or **New speaker** on that line.
   - Click ▶ to listen, correct mistakes in place, and tick **reviewed** (or press `Alt+Enter`).
   - Use the **unsure** filter and `Alt+↓` to inspect low-confidence words (underlined) or anomalous lines (repetition, non-Latin/Thai text).
   - Dashed **Missed speech** rows mark detected speech without lines. Click **+ add line here** to create a line, or **transcribe this part again** to re-run that segment.

   ![Check and fix](docs/images/check-and-fix.png)

4. **Save your work.** Download the transcript as `.txt`, `.srt`, or `.json`. With **Separate conversations**, each download is a `.zip` with one file per recording.

   ![Save your work](docs/images/save-ur-work.png)

## Choosing a model

The **Speech model** list in step 2 shows each model's quality and size. Your browser remembers your choice.

- Downloads run one at a time, and you can stop them. The app verifies each file's checksum and saves the model to `models/<name>/` in the data folder.
- To free disk space, click the trash icon of a model. If it's the model in use, the app says which model it uses next. If no model is left, download one before you transcribe again.
- A general model that's already in your Hugging Face cache counts as installed.

| Model | Download | Notes |
|---|---|---|
| `small` | ~0.5 GB | Default for CPU; fast |
| `medium` | ~1.5 GB | Balanced; slower on CPU |
| `large-v3-turbo` | ~1.6 GB | Fast, near `large-v3` accuracy |
| `large-v3` | ~3 GB | Most accurate; default with GPU (~6 GB VRAM) |
| `openthai` | ~1.6 GB | Thai, also writes English: [OpenThai 2.1 ASR Offline](https://huggingface.co/iapp/OpenThai2.1-ASR-Offline-20261212); most accurate for Thai. Free for commercial use only if your group earns USD 10 million a year or less ([license](https://huggingface.co/iapp/OpenThai2.1-ASR-Offline-20261212/blob/main/LICENSE)). Downloads from a [converted copy](https://huggingface.co/chawinkn/thai-whisper-turbo-ct2). |
| `typhoon` | ~6.2 GB, ~3 GB after | Thai only: [Typhoon Whisper Large v3](https://huggingface.co/typhoon-ai/typhoon-whisper-large-v3). By downloading, you accept its [publisher's terms](https://opentyphoon.ai/tac). The app converts it after the download, which needs about 9.5 GB of free disk space and 4 GB of free memory. |
| `pathumma` | ~3 GB | Thai only: [Pathumma Whisper Large v3](https://huggingface.co/PogusTheWhisper/Pathumma-whisper-th-large-v3-natural-noise-finetuned), noise tuned. Downloads from a [converted copy](https://huggingface.co/chawinkn/pathumma-large-v3-noise-ct2). |

Enter custom Hugging Face CTranslate2 repositories or local folders under **Use a different model (advanced)**. A repository downloads when you first run it.

### Converting another Whisper model

To use a Whisper model that isn't in the list and isn't in CTranslate2 format, convert it once:

```bash
pip install ".[convert]"
python -m transcribey.convert_model REPO_ID
```

Replace `REPO_ID` with the model's Hugging Face name, such as `openai/whisper-tiny`. The command prints the folder to enter under **Use a different model (advanced)**.

For Docker, convert the model on your computer, then add `-v "$PWD/transcribey_work/models:/data/work/models"` to `docker run`. Models that you download from the page are then saved there too.

### Installing speaker splitting

Speaker splitting is optional and needs a one-time install. It uses [NVIDIA Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) through [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)'s command-line tool, and runs on the processor.

To install it:

1. In step 1, under **Who speaks**, select **Several people: split automatically**.
2. Click **Download speaker splitting**.

The download is about 180 MB, and the installed files take about 420 MB in `diarizer/` inside the data folder. The page unpacks the files while they download, and shows the progress of what's left.

To delete speaker splitting, click the trash icon under a recording that's set to **Several people: split automatically**.

If you prefer a command, run one of the following, and then reload the page:

```bash
# Python (add --data DIR if the app uses another data folder)
python -m transcribey.install_diarizer

# Docker
docker run --rm -v transcribey_data:/data transcribey python -m transcribey.install_diarizer --data /data/work
```

> [!WARNING]
> The tool is a prebuilt program downloaded from the [sherpa-onnx GitHub releases](https://github.com/k2-fsa/sherpa-onnx/releases). It comes from the nightly build, because no stable release includes it yet, so its checksum can't be verified. The model's checksum is verified.

Limits:

- It finds at most eight speakers, and you can't tell it how many there are.
- When two people talk at the same time, the line goes to one of them.
- It's tested on Linux, and on Windows with two synthetic voices. The installer also picks a build for macOS, which is untested.

## Development

```bash
pip install -e ".[dev]"
python -m unittest discover -s tests       # run tests
bash scripts/check.sh --fix                 # lint and format (ruff, Biome, Prettier)
git config core.hooksPath .githooks        # set up pre-commit hook
```

| Path | Purpose |
|---|---|
| `src/transcribey/__main__.py` | CLI entry point and server startup |
| `src/transcribey/desktop.py` | Entry point of the Windows app |
| `packaging/` | Windows app: PyInstaller spec, installer script, audio-only FFmpeg build, and tests |
| `src/transcribey/project.py` | State persistence, review rules, exports |
| `src/transcribey/transcribe.py` | Engine worker, Whisper loading, background jobs |
| `src/transcribey/server.py` | HTTP server, API routes, Range audio streaming |
| `src/transcribey/models.py` | Model catalog and what is installed |
| `src/transcribey/installs.py` | Downloads started from the page |
| `src/transcribey/fetch.py` | HTTPS download with resume and checksum |
| `src/transcribey/static/` | Frontend assets (reloaded on refresh, no build step) |
| `src/transcribey/convert_weights.py` | Converts a downloaded model for the app |
| `src/transcribey/convert_model.py` | Command that converts any Whisper model |
| `src/transcribey/diarize.py` | Speaker splitting: runs the sherpa-onnx tool |
| `src/transcribey/nvidia.py` | NVIDIA files of the Windows app: which card, which files, loading them |
| `src/transcribey/install_diarizer.py` | Speaker splitting installer |

Static files in `static/` reload on browser refresh. Python changes require restarting the server.

## Troubleshooting

- **No NVIDIA graphics card found**: Ensure the card supports CUDA 12 and drivers are installed. With Docker, verify `--build-arg GPU=1` and `--gpus all`.
- **GPU out of memory**: Transcribey automatically falls back to CPU. To stay on GPU, pick `large-v3-turbo` or `medium`.
- **Port already in use**: Another program uses the port. Start with `--port 8766` or adjust Docker port mapping (`-p 127.0.0.1:8766:8765`).
- **Another Transcribey is already using the folder**: Only one copy at a time can use a data folder, so that two copies don't overwrite each other's work. Use the copy that's running, or close it and start again. To run two at once, give the second one its own folder and port: `transcribey --data OTHER_FOLDER --port 8766`.
- **The saved project could not be read**: Transcribey starts an empty project and keeps the old file as `project.broken-TIME.json` in the data folder. The audio copies stay in `audio/`, also when you click **Start over**.
- **Reset data**: Click **Start over** in the UI, delete `transcribey_work/`, or remove the Docker volume (`docker volume rm transcribey_data`).

## Credits

Self-hosted fonts under SIL Open Font License 1.1: [Inter](https://rsms.me/inter/), [Noto Sans Thai](https://fonts.google.com/noto/specimen/Noto+Sans+Thai), and [JetBrains Mono](https://www.jetbrains.com/lp/mono/). See `src/transcribey/static/FONTS-LICENSE.txt`.

The Windows app uses [FFmpeg](https://ffmpeg.org), under the [LGPL 2.1 or later](https://www.gnu.org/licenses/old-licenses/lgpl-2.1.html). Each release attaches the FFmpeg and [PyAV](https://github.com/PyAV-Org/PyAV) source that the app was built from.

Speaker splitting downloads these at install time:

- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx), under the [Apache License 2.0](https://github.com/k2-fsa/sherpa-onnx/blob/master/LICENSE).
- [NVIDIA Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization), under the [OpenMDW License Agreement 1.1](https://openmdw.ai/license/1-1/).
