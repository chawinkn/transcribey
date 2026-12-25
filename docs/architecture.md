# Architecture

Local app that turns audio (Craig multi-track Discord zips are one input) into a per-speaker transcript with
faster-whisper, then serves a browser UI to listen Line by Line and fix mistakes. Nothing leaves the
machine. Thai and English (mixed included) come first: the Thai models, Line splitting and joining,
and the review rules are tuned for them; other languages run through auto-detect, untested.
Visual rules for the page: `docs/DESIGN.md`.
Dependencies: stdlib only, plus `faster-whisper` (which pulls in `av` and `numpy`). Domain terms:
`GLOSSARY.md`; user-facing changes: `CHANGELOG.md`.

Import direction: `project` <- `audio` <- `diarize` <- `transcribe` <- `server` <- `__main__` and `desktop`, no
cycles.
`models`, `fetch` and `nvidia` import no other module of the package. `transcribe` also imports
`models` and `nvidia`;
`install_diarizer` imports `diarize` and `fetch`; `installs` imports `diarize`, `fetch`,
`install_diarizer`, `models` and `nvidia`; `server` also imports `installs`, `models`, `nvidia` and
`diarize`; `desktop`
also imports `installs` and `convert_weights`. All of it is the
`transcribey` package under `src/` (modules import each other with `from . import`); `main()`
in `__main__.py`, run as `transcribey` or `python -m transcribey`, wires `Project(dir)`,
`Job(proj)` and `server.make_server(host, port, proj, job)`. Tests are one file per module in
`tests/` (`test_project.py`, `test_lines.py`, `test_engine.py`, `test_job.py`, `test_server.py`, `test_diarize.py`, `test_installs.py`, `test_fetch.py`, `test_convert.py`, `test_desktop.py`,
and `test_page.py` for `app.js`, which drives headless Chrome through `page.js` and is skipped
outside CI without Node and Chrome),
with the shared helpers and fake engines in `tests/helpers.py`. Dependencies,
entry point and ruff settings are in `pyproject.toml`.

## `project.py`

`Project(data_dir)` owns the state `{recordings, speakers, lines, seq, separate}` behind a private
RLock; callers never see the lock or the dict.

- A Recording is `{id, name, file, ext, duration, source, split, speaker}` plus, once set, `run`,
  `speech`, `dismissed`, `deleted_by_hand`, `moved_by_hand` and `turns` (`[start, end, Speaker id]`
  from the last split run). A Speaker is `{id, name}`. A Line has `rec` (Recording) and `spk`
  (Speaker). `speaker` is null while `split` is true.
- Reads return copies: `state()`, `recording()`, `turns()` (empty unless split), `audio()`,
  `export()`.
- `separate` (Separate conversations) changes only what is read. Lines come in the order of their
  Recordings instead of by time, and `export()` returns a `.zip` with one file per Recording when at
  least two have Lines.
- Every mutation locks and saves itself to `project.json` (tmp file, `fsync`, `os.replace`): `add_upload`,
  `edit_lines`, `add_line_after`, `add_line_at`, `delete_line`, `rename_speaker`, `merge_speakers`,
  `update_recording`, `remove_recording`, `replace_lines`, `replace_stretch`, `set_speech`,
  `dismiss_missed`, `set_separate`, `reset`.
  - A Speaker with no Lines who is no Recording's `speaker` is dropped (`_prune`).
  - `update_recording` changes only the keys given (`name`, `split`, `speaker`). Changing `split`
    keeps each Line's Speaker. `speaker` (an id, or `"new"`) applies only when not split and moves
    the Recording, its Lines and its turns. A rename also renames the Speaker if the two share a
    name and no other Recording uses that Speaker.
  - `edit_lines` accepts `spk` (an id, or `"new"`; all `"new"` in one call share one Speaker), sets
    `moved_by_hand` and moves that stretch of the stored turns.
  - `merge_speakers` moves Lines, Recordings and turns from one Speaker to another.
  - `add_line_at` picks the Speaker from the turns, else the Recording's `speaker`, else the nearest
    Line, else a new one.
  - `replace_lines` is the full run: stores the Recording's `run` record (model, language, detected,
    vocabulary, device, time; built by `Job` from `RunOptions`) and `speech`, clears `dismissed`.
    With `turns`, each segment's `who` cluster maps to a Speaker: the previous split run's Speakers
    are matched one to one by time overlap, so typed names survive; the rest become `Speaker N`.
  - `replace_stretch` swaps only the Lines whose midpoint is inside the stretch and keeps run,
    speech and dismissed.
  - Deleting a Recording's last Line clears its `run`.
  - `reset()` removes only `project.json`, `project.v1.json`, the audio copies of the listed
    Recordings (and `audio/` when that leaves it empty) and leftover split audio, never the data
    dir. `kept_audio()` names `audio/` when other files are in it, and `kept_projects()` the data
    dir when a `project.broken-*.json` is in it; both are sent in `/api/state`, and the page's
    confirmation says so. `reset()` also clears `notice`.
  - `reset()` and `remove_recording()` retry a failed delete for `DELETE_WAIT` (Windows holds a
    file that is being played). What stays is named in `<dir>/delete-later.json`, deleted at the
    next start or delete, and returned as the folder, sent as `left` in the reply. The page lets go
    of the player's file before it asks for either.
- Migration: a `project.json` without `recordings` is converted in memory on open (each old speaker
  becomes a Recording with the same id and a Speaker of the same name). Before the first save, the
  original is copied to `project.v1.json`, unless that file exists.
- One process per data folder: `Project()` takes `lock_folder()` on `<dir>/transcribey.lock`
  (`flock`, or `msvcrt.locking` on Windows) before it reads anything, and raises `FolderInUse`. The
  system drops the lock when the process ends, so the file stays and is never deleted. Projects of
  one process share the lock. A drive without locks prints a warning and opens.
- A `project.json` that cannot be parsed is renamed to `project.broken-<time>.json`, and `notice`
  says so (printed, and sent as `notice` in `/api/state`). JSON of the wrong shape counts as
  unparsable (`_check_shape()`). An `OSError` while reading it goes to the
  caller instead, so that a file that may be fine is left alone.
- Audio copies live in `<dir>/audio/<rid><ext>`. A new Recording skips every id that already has an
  audio file, so no upload overwrites one. All IDs (`s…` Recording, `p…` Speaker, `l…` Line)
  come from one counter, `seq`.
- `add_upload` raises `ValueError` carrying the user-facing message, also when fewer bytes than
  `length` arrive. A `.zip` is unpacked whole before any track is added, and `_register` adds all
  files or none. An upload's temporary files start with `transcribey-upload-`; whoever takes the
  lock removes those that an interrupted upload left.
- `state()` computes, and stores nothing of it (it also leaves out `turns`):
  - per Recording: `touched` (a Line reviewed, retyped against `orig`, deleted by hand or moved to
    another Speaker since the last run) and `missed` (Missed speech: `speech` minus Line coverage,
    stretches of at least `MISSED_MIN_VOICE`, minus `dismissed`);
  - per Line: `edited`, `mixed`, `unsure_words` (character spans of words under `UNSURE_WORD_PROB`),
    `reasons` and `unsure`. `reasons` can be unsure word, repeated phrase, foreign letters, timing,
    missed speech. Edited Lines have none.
- All review rules live here and run at read time on the current text and times, so a rule change
  applies to old Lines too. `review_flags` combines `unsure_spans`, `repeats`, `foreign_letters`,
  `too_fast` and `too_slow`; `transcribe.py` runs none of them.
- Pure helper functions: `hms`, `srt_time`, `speaker_name_from`, `probe_duration`,
  `missed_stretches`, `overlap`, `speaker_for`. `remove_split_audio` deletes leftover
  `<dir>/diarizer/split-*.wav`.

## `diarize.py` and `install_diarizer.py`

Speaker splitting runs NVIDIA Nemotron 3 Diarization through sherpa-onnx's
`sherpa-onnx-online-speaker-diarization`, as a subprocess on the CPU.

- Files in `<data>/diarizer/`: `bin/` (the tool; on Windows also its DLLs), `lib/` (ONNX Runtime,
  other systems) and `model.onnx`. A run adds a temporary `split-*.wav`.
- `diarizer_state(data_dir)` is `installed`, `missing` or `unsupported` (no build in `PLATFORMS`).
  `SIZE` (about what an install downloads) is sent to the page; `NEED` (about what it takes on
  disk at its peak) is for the free space check.
- `turns(audio_path, data_dir, cancelled)` writes a 16 kHz mono WAV from `audio.frames()`, runs the tool in
  that folder and returns `[[start, end, cluster]]` parsed from stdout and stderr (turns may
  overlap), or None when cancelled (the process is killed). A nonzero exit raises `RuntimeError`.
- `install_diarizer.py` is run as `python -m transcribey.install_diarizer [--data DIR]`. It
  downloads through `fetch.download` the nightly tool (no checksum) and the model (`MODEL_SIZE`,
  `MODEL_SHA256`), copies only the needed archive members, and replaces `<data>/diarizer/` only when
  complete. It refuses to replace a folder that is neither empty nor an earlier install.
- Each archive is decompressed once, in a thread that reads the file while it downloads. The model's
  size and checksum are still checked before anything is installed. If a download starts again from
  the beginning, or the unpacking fails, it runs again on the downloaded file. A file in an archive over
  `MEMBER_LIMIT` is refused.
- `install(data_dir, system, on_progress, cancelled, prefix, on_unpack)` serves both the command
  and `Installs`.
- `removable(data_dir)` is true for an install in the data folder itself, not linked from
  elsewhere; `/api/state` then sends its size on disk as `env.diarizer.disk`.

## `models.py`, `installs.py`, and `fetch.py`

- `models.MODELS` is the one model catalog (`MODEL_INFO` by name). Each `source` is a Hugging Face
  repo, a pinned revision, and size and SHA-256 per file. A Thai model also has a `repo`, its
  publisher's, and may have `terms`. OpenThai and Pathumma download converted copies. Typhoon's
  terms don't clearly allow a copy, so it has `convert`: its `source` is the publisher's original.
- `folder_state(data_dir, name)` looks only at `<data>/models/<name>/`: installed, incomplete or
  missing. A Thai folder needs only `MODEL_FILES`, which every converter writes. `load_dir()` is the
  folder a listed model loads from: that one if installed, else, for a general model, the Hugging
  Face cache snapshot that holds every file (`cached_dir()`; the Docker image ships `large-v3`
  there). `model_state()` is installed when there is such a folder.
- `model_catalog(data_dir)` is sent to the page in `/api/state` `env.models`, with each model's
  `state`, `terms` and `removable` (it has a folder in the data folder). A Thai model also has
  `vocabulary_max`, the vocabulary characters it uses.
- `Installs(data_dir, job)` runs downloads on one worker thread; the rest wait in a queue. A name is
  a model's, `diarizer`, or `nvidia`. `add`, `cancel` and `remove` return why not, or None. `status()` gives
  `{phase, got, total, error}` per name; `phase` is `waiting`, `downloading`, `checking`,
  `unpacking`, `converting`, `done`, `cancelled` or `error`. While `unpacking`, `got` and `total`
  count what is unpacked (speaker splitting: archive bytes read; NVIDIA: bytes written). `close()` stops everything.
- A download needs the free space first, writes into a `.part-` folder, and renames it into place
  only when complete. On start, `Installs` removes `.part-` leftovers that nothing has written to
  for an hour (`STALE`), because another copy of the app may share the folder.
- A model with `convert` is converted inside the same `.part-` folder by a child process
  (`convert_weights`; in the packaged app, `Transcribey.exe --convert`), so stopping it frees its
  memory at once.
- Deletion renames the folder to a `.part-` name first, so a stop halfway never leaves a model,
  speaker splitting or NVIDIA files that look installed. Speaker splitting stays while a run splits
  speakers (`job.unless_splitting`).
- Locks: `Installs` holds its lock while it calls `job.unless_using(folder, change)`, which takes
  the `Job` lock. The order is always `Installs`, then `Job`, never the reverse.
- `fetch.download(url, dest, sha256, size, on_progress, cancelled)` accepts only HTTPS, redirects
  included. It resumes a dropped connection, gives up after `RETRIES` attempts that get no further,
  checks size and checksum, and raises `OSError` or `Cancelled`.

## `nvidia.py`

The NVIDIA files that let CTranslate2 use a card on Windows: `cublas64_12.dll` and
`cublasLt64_12.dll` (and their license) from the pinned `nvidia-cublas-cu12` wheel on PyPI, in
`<data>/nvidia/`. CTranslate2's Windows wheel is built without cuDNN, so cuDNN isn't needed.

- `state(data_dir)` is `installed`, `missing` (the page offers the download), `driver` (the card is
  fine, the driver is older than `MIN_DRIVER`) or `""`. Only 64-bit Windows with a card of
  `MIN_COMPUTE` and `MIN_MEMORY` gets an offer, and a Python installation that already has the
  files (pip or `PATH`) doesn't.
- `card()` and `small_card()` ask `System32\nvidia-smi.exe`. Only an answer with a card is kept,
  and after a timeout the next question waits `RETRY_SECONDS`.
- `small_card()` is true below `LARGE_MEMORY`. The page then starts with Whisper Small and says
  that the large models don't fit.
- `use_data(folder)` is called by `Job`. `load()` loads both DLLs by full path in the engine's
  process, so that CTranslate2, which asks by name, gets them and none from the `PATH`. The
  server's process never loads them, so deletion only needs the engine's process to end.
- `usable()` is false in the packaged app until the files are installed (and after a failed load),
  which makes `cuda_count()` 0. Elsewhere it is always true.
- The page gets `env.nvidia` in `/api/state`: `{state, size, disk, need, small_card, old}`, sizes in bytes.
  `old` means an `nvidia` folder that isn't `installed`, which the page can delete. The tests are
  `tests/test_nvidia.py` and `tests/test_nvidia_page.py` (headless Chrome, skipped without it).
- `Installs` downloads the wheel with `fetch.download`, keeps the members in `FILES`, and renames
  the folder into place. `add("nvidia")` is refused unless the state is `missing`.
  `remove("nvidia")` goes through `Job.unless_busy`, which drops the idle engine first.
- The idle engine's key includes `installed()`, so the first run after a download loads a new one.
- `packaging/check_nvidia.py` downloads and loads the real files on Windows, without a card. It
  also fails when `ctranslate2.dll` starts to name another NVIDIA library.

## `transcribe.py`

**Models**
- `convert_model.py` is a separate optional module, run as
  `python -m transcribey.convert_model` (needs the `convert` extra: `ctranslate2`,
  `transformers`, `torch`) that converts any Hugging Face Whisper model into
  `<data>/models/<name>/` (`output_dir()` there uses `models.model_dir()`). It imports `models`; the
  app never imports it.
- `convert_weights.py` converts a downloaded safetensors model (F32 or F16) to float16 with only
  `ctranslate2` and `numpy`: it gives CTranslate2's Whisper loader the arrays in place of a
  `transformers` model.

**`WhisperEngine(model_name, prefer_cpu, on_status)`** is only the Whisper side.
- Loads CUDA float16, then CUDA int8_float16, then CPU int8; `use_cpu()` reloads on the CPU;
  `available()` is static, and only looks for `faster_whisper`: loading it takes a second, and only
  the engine's process needs it.
- Own PyAV `load_audio`, not faster-whisper's loader. It reads through `audio.frames()`, which the
  diarizer also uses. A file that can't be read to its end raises `BadAudio`, with the reason in
  words for the user, so a part of a Recording never passes for all of it.
- `_Features` replaces faster-whisper's feature extractor. It gives bit for bit the same array, but
  computes the spectrum in blocks of `FEATURE_BLOCK` frames, which takes over 2 GB less for a 1-hour
  track. The mel product stays one operation: in blocks, its last digits can differ. It calls the library's `stft`, so `pyproject.toml` bounds the
  `faster-whisper` versions to those that `FeaturesTest` ran against.
- `transcribe(path, language, prompt, clip=None)` returns
  `(seconds, iterator of {start, end, text, conf, no_speech, words})`; the detected language is in
  `.language`. A `clip` cuts the audio, padded by `CLIP_PAD`, with times staying absolute.
  `clip_timestamps` is not used because it turns VAD off.
- `voice(path)` returns `[[start, end]]` from faster-whisper's VAD.

**`ProcessEngine`** has the same interface and runs `INNER` (a `WhisperEngine`) in a spawned child
(`_engine_worker`; Pipe messages status, ready, failed, start, seg, end, error, bad_audio,
transcribe, voice).
- A native crash raises `EngineCrashed` instead of killing the server; a crash while loading on the
  GPU retries on the CPU.
- While it waits for the child, it polls `cancelled()`. When that is true, it ends the process and
  raises `Stopped`, so **Stop** also works while a model loads or a long Recording is read. `Job`
  drops the engine after every run that doesn't end as `done`.

**`Job(project, engine_cls=ProcessEngine)`** holds the rules.
- `start(opts)` loads a listed model from `load_dir()`, never by name, and refuses it when there
  is none. A custom model in the advanced box goes to faster-whisper as typed, which downloads it
  if needed.
- `unless_using(folder, change)` refuses while the current run uses the model in `folder`, and drops
  an idle engine that holds it before it calls `change`.
- `start(opts)` validates, then runs a daemon thread (`_thread`). `opts` become
  `RunOptions(model, source, language, prefer_cpu, prompt, check, stretch)`. Modes: full run;
  `check` = voice only; `stretch` = one Recording's `start`/`end` transcribed again. `opts` names
  the Recordings in `recordings`. A full run that includes a split Recording is refused unless the
  diarizer is installed.
- `status()` returns a snapshot (polled at `/api/status`, `elapsed` computed inside); also
  `cancel()`, `running`, `wait(timeout)` and `unless_running(rid, change)`, which refuses a change
  to a Recording in the current run. `ids` lists the Recordings of the run and `spans` maps each to
  the `[start, end]` of its Lines so far; the page draws them as live timeline lanes. `skipped`
  lists split Recordings in which no speaker was found (left unchanged; the run goes on). `failed`
  is `"split"` when the error came from finding who speaks, else null. `unread` lists
  `[id, name, why]` for each Recording whose audio raised `BadAudio` (left unchanged; the run goes
  on, without a graphics card fallback). `note` collects the run's warnings, which the page keeps
  after the run; a later run on the same engine repeats the ones from loading it. `elapsed` is the whole run;
  `listen` leaves out the time spent finding who speaks, for the page's time estimate.
- A full run of a split Recording calls `diarize.turns` before transcribing. A part transcribed
  again reuses the stored turns.
- Per Recording it collects Lines from `lines_from_segments()` into a local list and calls
  `project.replace_lines` only on success, so a failed or cancelled run keeps that Recording's
  previous Lines; earlier Recordings stay saved.
- CUDA failure mid-job: `engine.use_cpu()`, then redo that Recording once. The engine is reused while
  (model, prefer_cpu) is unchanged and dropped if its process crashed.
- Decode options are the `DECODE` constant. The Thai models go through faster-whisper's
  `BatchedInferencePipeline` with `batch_size=1` and `chunk_length=15`; other models use
  `WhisperModel.transcribe`. Whisper writes at most 224 tokens per window, and 30 seconds of Thai
  can need more. The Thai models write no time marks, so the plain reader can end a window inside a
  word. The batched pipeline ends a window at a pause where there is one, and cuts speech without a
  pause at the 15 s limit. It decodes each window once, without the retries of the plain reader.
  Both readers get the vocabulary as `hotwords` only: with `initial_prompt` too, a window's prompt
  holds it twice, and a general model then stops with an error on a long list. A Thai model gets
  only the whole terms at the start of the list that fit in its `vocabulary_max` characters
  (without a comma, the list is cut at that length), because a longer list garbles its text. With a
  `vocabulary_max` of 0, it gets no vocabulary. The run record keeps the full list.
- Small with Thai selected is the exception: it goes through the pipeline with `batch_size=4`
  (`BATCH`) and `without_timestamps=False`.
- `add_nvidia_dll_dirs()` and `cuda_count()` are module functions.
- Tests pass a fake `engine_cls` (duck typing; `transcribe(..., clip=None)` and `voice`).

**`lines_from_segments(segments, turns=None)`** turns segments into Lines:
- drops empty text and segments with no_speech > 0.8 and conf < -1.0;
- splits at word pauses >= 0.6 s (`LINE_GAP`), snapping the cut to a word start or syllable edge,
  cap 15 s (`LINE_MAX`, the length of a window);
- each Line carries `words` [{text, prob}]; split Lines get confidence from word probabilities;
- `_join_fragments` then joins a Line cut inside a Thai word (the next starts with a vowel or mark
  that cannot start a word, or this one ends with a vowel that needs a consonant after it) and a
  run of tiny Lines (<= 3 chars, < 0.6 s apart) with the Line after it, within the 15 s cap.
- with `turns`, each word takes the speaker who overlaps its last `WORD_TAIL` seconds, a change
  shorter than `FLIP_MIN` is ignored, segments are also split where the speaker changes (without
  cutting a Thai word), and each Line carries `who`. Lines of different speakers join only across a
  cut inside a word.

## `server.py`

- `Handler` (stdlib `BaseHTTPRequestHandler`) reads `self.server.project` and `.job`.
  `make_server()` builds the `ThreadingHTTPServer` on `--host` (default 127.0.0.1; Docker uses
  0.0.0.0). On Windows it turns address reuse off, so a taken port fails. `stop_work()` cancels a
  running job and closes `Installs`; `__main__` and `desktop` both end with it.
- `Handler.allowed()` answers 403 to any request whose `Host` is not 127.0.0.1, localhost or [::1]
  (DNS rebinding) and to any POST whose `Origin` differs from `Host` (cross-site).
- JSON API under `/api/*`: state, status, transcribe (`recordings`), cancel, lines (updates may
  carry `spk`), line/add (`after`, or `rec` + `start` + `end`), line/delete, missed/dismiss (`rec` +
  `start` + `end`), speaker (`id`, `name`), speaker/merge (`from`, `into`), recording (`id`,
  `name?`, `split?`, `speaker?`), recording/remove (`id`), separate (`separate`: true or false),
  reset, upload. The JSON POST routes are in the `POST` dict. `/api/state` returns `recordings`,
  `speakers`, `lines`, `separate`, `notice`, `kept_audio`, `kept_projects` and `env`, where `env.diarizer` is `{state, size}`
  and `env.packaged` is true in the packaged app.
- Downloads: `GET /api/installs` returns `{items}` from `Installs.status()`. `POST /api/install`,
  `/api/install/cancel` and `/api/install/remove` take `{name}`, are in the `INSTALL_POST` dict, and
  answer 400 with the reason. `make_server()` creates `Installs` after it takes the port, so a
  second copy that cannot start leaves running downloads alone.
- Every reply carries `X-Frame-Options: DENY`.
- While a Recording is in a run, `split`, `speaker` and remove on it answer 400 "Stop the
  transcription first"; `reset` does so during any run.
- `/audio/<rid>` has hand-rolled Range support (browser seeking needs it). `/export.{txt,srt,json}`
  downloads the transcript, as `application/zip` with Separate conversations.
- `/api/upload` streams the raw body (name in `?name=`) and accepts audio files or a `.zip` of
  tracks (Craig names them `1-name.flac`; `speaker_name_from` strips the prefix).

## `static/` and `__main__.py`

- `static/` (inside the package, shipped as package data) is the whole frontend: `index.html`
  (markup, at `/`), `app.js`, `style.css` and three self-hosted `.woff2` fonts (Inter, Noto Sans
  Thai, JetBrains Mono; notice in `FONTS-LICENSE.txt`), all served from the `STATIC` map in
  `server.py`. Each file is re-read on every request, so an edit needs only a browser reload. The
  fonts are sent with `Cache-Control: public, max-age=604800`, everything else `no-store`. No build
  step.
- Line edits (text, reviewed, speaker, replace all) wait in `pend` until the server confirms them.
  A failed save is retried, one request at a time; `refresh()` puts what still waits back over the
  server's Lines, and `beforeunload` warns while anything waits.
- The page is four steps; steps 3 and 4 stay hidden until Lines exist. The review area is one
  `details#review` ("Transcript lines"), closed by default and closed again by `showEnd()` whenever a
  job ends. Dialogs use one `<dialog>` (`ask`, `tell`), not `confirm()` or `alert()`.
- The chosen speech model is kept in `localStorage` (`transcribey.model`). A finished download does
  not change the model in use. `app.js` polls `/api/installs` every second while a download is
  active, and reads it again when the tab becomes visible.
- `__main__.py`: argparse, builds `Project` (and exits with the reason when the data folder is in
  use or unreadable) and `Job`, starts the server and removes leftover split
  audio. `serve()` handles Ctrl+C, SIGTERM and SIGHUP (unless ignored) by cancelling a running job
  and waiting up to 5 s, then closes `Installs`; the engine child ignores SIGINT.

## `desktop.py` and `packaging/`

`desktop.py` is the Windows app. It isn't used by the command or by Docker.

- `main()` gives a windowed app its missing stdout and stderr, then calls `freeze_support()` for
  the engine's process. `--convert SRC DST` only runs `convert_weights`, and exits with 1 and a
  traceback on failure, because an unhandled exception would open a dialog.
- One copy runs at a time: a named mutex, which the installer checks as `AppMutex`. A second start
  brings the first window, or a message box of that copy, to the front. While the first copy shows
  neither (it starts or closes), the second one waits up to `WAIT_SECONDS`, takes over if the mutex
  comes free, and else says so.
- The package holds no NVIDIA files: the card is used only with the files of the data folder
  (`nvidia.usable()`).
- Data is in `%LOCALAPPDATA%\Transcribey`. The server takes port 48765, so the page's
  `localStorage` survives, or any free port when that is taken.
- The window is pywebview with WebView2. Without WebView2, a message box links to its download.
  Before it shows, `fit_to_screen()` shrinks it to the screen's working area if needed and centers
  it there, because pywebview does neither.
- Closing asks first while a job or a download runs. A confirmed close hides the window, takes the
  focus from the field in use so that its name saves, waits `SAVE_SECONDS` for the page to save, and
  then destroys the window. If the page then still holds an unsaved edit (it cancels a
  `beforeunload`), or gives no answer in `PAGE_SECONDS`, the window shows again and asks first. The
  handler is on the form's `FormClosing`, so that a Windows shutdown or log-off closes at once, also
  while a question is open.
- When another process holds the data folder (the `transcribey` command pointed at it), or the
  project or lock file can't be opened, `run()` shows why in a message box, leaves the files alone,
  and opens no window.
- `packaging/transcribey.spec` builds the one-folder app, with the license files of what it holds
  in `licenses/`. It leaves out ONNX Runtime: `pause_detector.py`, a runtime hook, takes the place of
  the `onnxruntime` module and runs faster-whisper's Silero VAD with NumPy. `launch.py` is its entry
  script. `installer.iss` (Inno Setup) makes the per-user setup file, which leaves the data folder
  alone on uninstall.
- `packaging/smoke_test.py` installs the app, tests it (through the page's DevTools port too), saves
  exports with real mouse input, splits the speakers of a clip with two voices, opens it again offline
  to check that the data and the downloaded model are reused, checks the window on three screen
  sizes, and times each start. It also closes and reopens the app at once, starts it while another
  program holds the data folder, the project file, or the lock file, uploads a Speex file, closes it
  with an unsaved edit, cancels and repeats a log-off under a running job, starts over while an audio
  copy is held open, deletes speaker splitting and the model in use from the page, and uninstalls
  it. With `NVIDIA_FILES`
  set, it also loads the real NVIDIA files in the installed app and deletes them. With `typhoon`, it
  only downloads and converts that model, and transcribes a clip with it.
- `packaging/media/build.py` builds the app's own PyAV against an FFmpeg under the LGPL that has every
  demuxer and audio decoder for files, and no video decoders, encoders, muxers, or outside libraries.
  It leaves the wheel and both source archives in `build/media/dist`, which the workflow caches.
  Python and Docker installs keep the official wheel.
- `packaging/check_media.py` compares that PyAV with the official one on one file per format and on
  damaged files, and the pause detector with ONNX Runtime. `packaged` checks that the built app holds
  that PyAV, its license, and no ONNX Runtime. `report_size.py` prints the size of each part.
- `.github/workflows/windows.yml` runs all of this, fails when the setup file is over 45 MiB, and
  drafts a release on a `v*` tag, with the setup file and the FFmpeg and PyAV source archives. The
  release waits for the installer job and the Typhoon job. The Typhoon test downloads 6.2 GB, so a
  pull request runs it only with the label `test-conversion`.
