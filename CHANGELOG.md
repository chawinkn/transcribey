# transcribey

## 0.13.2

### Patch Changes

- Whisper Small with **Thai** selected transcribes faster. In our tests it took about half as long on a 4-core processor, and less than half as long on an NVIDIA graphics card. It also made fewer mistakes, and lines can break at different places. Other models and languages transcribe at the same speed ([#87](https://github.com/chawinkn/transcribey/pull/87)).
- A line of Thai text no longer starts long before its speech after a long pause, with any speech model ([#87](https://github.com/chawinkn/transcribey/pull/87)).
- A recording that can't be read no longer ends the run. The app transcribes the others, and at the end it names each file that it couldn't read and says why. A damaged or incomplete file doesn't show a graphics card error anymore ([#88](https://github.com/chawinkn/transcribey/pull/88)).
- **Stop** works within a few seconds, also while the app loads a model or reads a long recording ([#88](https://github.com/chawinkn/transcribey/pull/88)).
- A long recording needs much less memory ([#88](https://github.com/chawinkn/transcribey/pull/88)).
- A warning, such as why the app used the processor, stays on the page after the run ([#88](https://github.com/chawinkn/transcribey/pull/88)).
- In the Windows app, step 4 names the folder that holds your work ([#88](https://github.com/chawinkn/transcribey/pull/88)).

## 0.13.1

### Patch Changes

- [#86](https://github.com/chawinkn/transcribey/pull/86) [`a980286`](https://github.com/chawinkn/transcribey/commit/a9802869dd4289f4c590ecbfd0ac35ed74465741) Thanks [@chawinkn](https://github.com/chawinkn)! - Speaker splitting is ready sooner after its download, because the app unpacks the files while they arrive, and only once. While the app unpacks speaker splitting or NVIDIA's files, the page says so and shows how far it is, and **Stop** works. With animation effects turned off in Windows, a progress bar without a percentage no longer looks empty.
- [#86](https://github.com/chawinkn/transcribey/pull/86) [`ab1715a`](https://github.com/chawinkn/transcribey/commit/ab1715abe7336326f5bd07ee094c63e13f3a22aa) Thanks [@chawinkn](https://github.com/chawinkn)! - Delete any speech model that you downloaded, also the one marked **In use**. Before the delete, the app says which model it uses next, or that you need to download one.
- [#86](https://github.com/chawinkn/transcribey/pull/86) [`57b17a6`](https://github.com/chawinkn/transcribey/commit/57b17a6f9cb3eb4df52fbf711f55d73117aa8838) Thanks [@chawinkn](https://github.com/chawinkn)! - Delete speaker splitting from step 2, with the trash icon next to **Speaker splitting is installed**, also when you have no recordings. Your transcripts and speaker names stay.
- [#85](https://github.com/chawinkn/transcribey/pull/85) [`db60b6b`](https://github.com/chawinkn/transcribey/commit/db60b6ba7354b1e27a31dc8c92135c3bce69c7b6) Thanks [@chawinkn](https://github.com/chawinkn)! - In dark mode, the Windows app no longer flashes white while its window opens, is resized, maximized, or restored, or while the graphics process restarts. Where the page isn't painted yet, the window now shows the page's dark background, also when you switch Windows to dark mode while the app is open.

## 0.13.0

### Minor Changes

- [#78](https://github.com/chawinkn/transcribey/pull/78) [`637381d`](https://github.com/chawinkn/transcribey/commit/637381d30ec7e24d2b41630f4c03307454865a32), [#83](https://github.com/chawinkn/transcribey/pull/83) [`46465e8`](https://github.com/chawinkn/transcribey/commit/46465e8ec23b30e93092479af323a05512e483ca), [#80](https://github.com/chawinkn/transcribey/pull/80) [`a91c021`](https://github.com/chawinkn/transcribey/commit/a91c021422bb73c8ad44ef2547cfe9d4d96ff933) Thanks [@chawinkn](https://github.com/chawinkn)! - Install Transcribey on 64-bit Windows from one setup file, without Python, Docker, a terminal, or administrator rights. The app opens in its own window, which fits the screen also when that is small or scaled. The setup file holds no speech models: you download each one once from step 2, and it stays on your computer, also after an update or uninstall. The setup file is about 40 MB, the installed app takes about 145 MB, and neither holds anything from NVIDIA. The app comes with its own audio-only build of [FFmpeg](https://ffmpeg.org), under the LGPL. The setup file isn't signed, so Windows can show a warning before it runs ([#74](https://github.com/chawinkn/transcribey/issues/74), [#81](https://github.com/chawinkn/transcribey/issues/81)).
- [#82](https://github.com/chawinkn/transcribey/pull/82) [`87d967c`](https://github.com/chawinkn/transcribey/commit/87d967c7cdcfa19bc0b6f19bcdcba624c4b8d4b5) Thanks [@chawinkn](https://github.com/chawinkn)! - Use your NVIDIA graphics card in the Windows app. When the computer has a supported card, step 2 offers NVIDIA's files as a 0.6 GB download that takes 0.8 GB of disk space, and the next transcription uses the card without a restart. With less than 5.5 GB of graphics memory, the app starts with Whisper Small, because the large models don't fit. You can delete the files from the same place ([#75](https://github.com/chawinkn/transcribey/issues/75)).

### Patch Changes

- [#79](https://github.com/chawinkn/transcribey/pull/79) [`0990e79`](https://github.com/chawinkn/transcribey/commit/0990e79704084bdf5ba52bf11bcd37322a618155) Thanks [@chawinkn](https://github.com/chawinkn)! - Transcribey no longer loses your work in these cases. An edit that can't be saved stays on the page, and the page saves it again later. If the project file is damaged, Transcribey keeps it and tells you, instead of writing over it. An upload that is damaged or cut short adds nothing, and never replaces the audio of another recording. Only one copy of Transcribey can use a data folder at a time, and a second one stops and says why. To run two at once, give each its own folder with `--data`.
- [#78](https://github.com/chawinkn/transcribey/pull/78) [`74a8575`](https://github.com/chawinkn/transcribey/commit/74a8575ae1d2006bf79c0609803bd3759f50866b) Thanks [@chawinkn](https://github.com/chawinkn)! - The page shows its data sooner after you start the app, because the app no longer loads the speech engine first. On Windows, starting Transcribey on a port that another program uses now fails with a message, instead of sharing the port.

## 0.12.3

### Patch Changes

- [#73](https://github.com/chawinkn/transcribey/pull/73) [`5ca3f6f`](https://github.com/chawinkn/transcribey/commit/5ca3f6f92a52ddce8cab61ee8e23b488c305f594) Thanks [@chawinkn](https://github.com/chawinkn)! - A list under **Optional: teach it names and terms** no longer garbles Thai text or stops a run. OpenThai and Pathumma use only the terms that fit in the first 100 characters, so put the most important ones first. Typhoon does not use the list, because a single term garbles its text. The page tells you when the chosen model does not use the whole list. If you used a list with a Thai model, run the recording again ([#72](https://github.com/chawinkn/transcribey/issues/72)).

## 0.12.2

### Patch Changes

- [#71](https://github.com/chawinkn/transcribey/pull/71) [`564de2f`](https://github.com/chawinkn/transcribey/commit/564de2fd1899ebf3c84484167938c97d8f93400b) Thanks [@chawinkn](https://github.com/chawinkn)! - Lines from the Thai models stop in the middle of a word far less often, and a word no longer appears twice at a cut. The models now read the audio in parts that end at a pause, instead of every 15 seconds. A line can be 15 seconds long instead of 12, for every model. Run a recording again to get the new lines ([#70](https://github.com/chawinkn/transcribey/issues/70)).

## 0.12.1

### Patch Changes

- [#69](https://github.com/chawinkn/transcribey/pull/69) [`d31fbc2`](https://github.com/chawinkn/transcribey/commit/d31fbc2bb74c239767193557cc42ddeb01c910ff) Thanks [@chawinkn](https://github.com/chawinkn)! - With the **unsure** or **not reviewed** filter, `Alt+Enter`, `Alt+↓`, and automatic playback go to the next line instead of the first one. The reviewed count no longer ends in "null" when no line is unsure ([#68](https://github.com/chawinkn/transcribey/issues/68)).

## 0.12.0

### Minor Changes

- [#66](https://github.com/chawinkn/transcribey/pull/66) [`9b4c37e`](https://github.com/chawinkn/transcribey/commit/9b4c37ed59d843dbbd4288944dba402e7fe992b3) Thanks [@chawinkn](https://github.com/chawinkn)! - Download the Thai models from step 2, without a terminal. OpenThai 2.1 and Pathumma download ready to use. Typhoon downloads 6.2 GB from its publisher, and the app converts it on your computer. The page shows the terms of OpenThai and Typhoon before you download them. A Thai model that you converted earlier still works ([#61](https://github.com/chawinkn/transcribey/issues/61)).

## 0.11.0

### Minor Changes

- [#65](https://github.com/chawinkn/transcribey/pull/65) [`1082a12`](https://github.com/chawinkn/transcribey/commit/1082a123eedbbdd94c9d630b917d406546deb9c9) Thanks [@chawinkn](https://github.com/chawinkn)! - Keep several calls or interviews apart in one project. With two or more recordings, step 1 asks whether they are **One conversation**, as before, or **Separate conversations**. Separate conversations list their lines under each recording, and each download is a `.zip` with one file per recording ([#63](https://github.com/chawinkn/transcribey/issues/63)).

## 0.10.1

### Patch Changes

- [#64](https://github.com/chawinkn/transcribey/pull/64) [`8141cb8`](https://github.com/chawinkn/transcribey/commit/8141cb8f4bd456f1ddd065bdbc99ec755cfdbc74) Thanks [@chawinkn](https://github.com/chawinkn)! - The Thai models lose far fewer words in fast speech. They now read the audio in 15-second windows instead of 30, so that the text of each window fits. The time a run takes depends on the recording: with OpenThai 2.1 it was shorter for clearly read speech, and about half longer for one phone call. The general models don't change ([#60](https://github.com/chawinkn/transcribey/issues/60)).

## 0.10.0

### Minor Changes

- [#59](https://github.com/chawinkn/transcribey/pull/59) [`156ee07`](https://github.com/chawinkn/transcribey/commit/156ee075db2c31743886fe815d930c38023792c8) Thanks [@chawinkn](https://github.com/chawinkn)! - Step 2 lists the speech models with quality and size. **Download**, stop, delete, and choose the general models on the page, without a terminal. A download resumes when the connection drops, and its files are checked before the model counts as installed. Your browser remembers the model in use. The Thai models still need `python -m transcribey.convert_model` ([#56](https://github.com/chawinkn/transcribey/issues/56), [#57](https://github.com/chawinkn/transcribey/issues/57)).

- [#59](https://github.com/chawinkn/transcribey/pull/59) [`156ee07`](https://github.com/chawinkn/transcribey/commit/156ee075db2c31743886fe815d930c38023792c8) Thanks [@chawinkn](https://github.com/chawinkn)! - Install speaker splitting with one click in step 1, under a recording set to **Several people: split automatically**. The page says that the app can't verify the sherpa-onnx program that it adds ([#58](https://github.com/chawinkn/transcribey/issues/58)).

- [#59](https://github.com/chawinkn/transcribey/pull/59) [`156ee07`](https://github.com/chawinkn/transcribey/commit/156ee075db2c31743886fe815d930c38023792c8) Thanks [@chawinkn](https://github.com/chawinkn)! - **Breaking:** a run no longer downloads a listed model. It is refused until the model is on the computer, so download it in step 2 first. In `/api/state`, `env.models` entries have `title` and `note` instead of `label`, and `env.diarizer` has `size` instead of `command`. If you mount the models folder in Docker, remove `:ro` to download models from the page ([#55](https://github.com/chawinkn/transcribey/issues/55)).

### Patch Changes

- [#59](https://github.com/chawinkn/transcribey/pull/59) [`89eaf1f`](https://github.com/chawinkn/transcribey/commit/89eaf1fd94b271d41db7a0d95dd0479e57bad11b) Thanks [@chawinkn](https://github.com/chawinkn)! - When you merge two speakers, the dialog says how many lines move ([#51](https://github.com/chawinkn/transcribey/issues/51)).

## 0.9.0

### Minor Changes

- [#53](https://github.com/chawinkn/transcribey/pull/53) [`890cd5d`](https://github.com/chawinkn/transcribey/commit/890cd5de90a60da62706f1a85fb6e57f81e182dd) Thanks [@chawinkn](https://github.com/chawinkn)! - Speaker splitting for a file that several people share. Under **Who speaks**, set a recording to **Several people: split automatically**, and the run finds up to eight speakers on your computer. It is optional and needs a one-time install: `python -m transcribey.install_diarizer` ([#49](https://github.com/chawinkn/transcribey/issues/49), [#50](https://github.com/chawinkn/transcribey/issues/50)).

- [#53](https://github.com/chawinkn/transcribey/pull/53) [`890cd5d`](https://github.com/chawinkn/transcribey/commit/890cd5de90a60da62706f1a85fb6e57f81e182dd) Thanks [@chawinkn](https://github.com/chawinkn)! - Recordings and speakers are now separate. Several recordings can have the same speaker, a new **Speakers** panel in step 3 plays a sample, renames, and merges speakers, and each line can move to another speaker or a new one ([#48](https://github.com/chawinkn/transcribey/issues/48), [#51](https://github.com/chawinkn/transcribey/issues/51)).

- [#53](https://github.com/chawinkn/transcribey/pull/53) [`e3500ff`](https://github.com/chawinkn/transcribey/commit/e3500ffd073fdfba25c436180a14eaa126caa973) Thanks [@chawinkn](https://github.com/chawinkn)! - OpenThai 2.1 is in the model list as the most accurate Thai model. Install it with `python -m transcribey.convert_model openthai`. Its license allows free commercial use only for groups that earn USD 10 million a year or less ([#54](https://github.com/chawinkn/transcribey/issues/54)).

- [#53](https://github.com/chawinkn/transcribey/pull/53) [`890cd5d`](https://github.com/chawinkn/transcribey/commit/890cd5de90a60da62706f1a85fb6e57f81e182dd) Thanks [@chawinkn](https://github.com/chawinkn)! - **Breaking:** the project file and the JSON API changed shape. An older `project.json` is converted when you open it, and the original is kept as `project.v1.json` from the first change until **Start over**. Don't open a converted project with an older version: it can't play the audio, and saving there drops the recordings. To go back, first replace `project.json` with `project.v1.json`; changes made since the conversion are lost. The `.txt`, `.srt`, and `.json` downloads keep their format ([#48](https://github.com/chawinkn/transcribey/issues/48)).

### Patch Changes

- [#53](https://github.com/chawinkn/transcribey/pull/53) [`5e02040`](https://github.com/chawinkn/transcribey/commit/5e020404f8021a5e0ac5bcaf7af8a578fd794622) Thanks [@chawinkn](https://github.com/chawinkn)! - When a run fails, the page shows the error instead of staying on the progress view ([#52](https://github.com/chawinkn/transcribey/issues/52)).

## 0.8.0

### Minor Changes

- [#46](https://github.com/chawinkn/transcribey/pull/46) [`49804e5`](https://github.com/chawinkn/transcribey/commit/49804e5147deeb844c791ffb8089a84a0b02f062) Thanks [@chawinkn](https://github.com/chawinkn)! - Redesign of the page. It has a new look (glass panels, dark and light, self-hosted Inter, Noto Sans Thai and JetBrains Mono fonts) and four clear steps, with steps 3 and 4 shown once there are lines. The review area is one **Transcript lines** section that closes when a run ends. A player bar holds play, previous, next, stop, speed, loop and auto-next. The transcript shows live timeline lanes while it runs. Info tips explain each option. A styled dialog replaces the browser `confirm()` and `alert()`. The Show filter is now **all**, **unsure**, **not reviewed**, **TH/EN**; a reviewed line no longer shows as unsure. The custom model field is now **Use a different model**.

## 0.7.0

### Minor Changes

- [#45](https://github.com/chawinkn/transcribey/pull/45) [`a4cd35a`](https://github.com/chawinkn/transcribey/commit/a4cd35ae315d77e1960930aef2e027790c705de2) Thanks [@chawinkn](https://github.com/chawinkn)! - **Breaking:** the project is renamed from craig-transcriber to Transcribey, with no alias. Run it with `transcribey` or `python -m transcribey` (and `python -m transcribey.convert_model`). The default data folder is `transcribey_work/`: move your old `craig_work/` there, or start with `--data ./craig_work`. The Docker image is `transcribey` and the volume `craig_data` is now `transcribey_data`: copy the data over. The page and docs now describe multi-track or single-speaker audio, with Craig recordings as one supported input; each audio file is one Speaker.

## 0.6.1

### Patch Changes

- [#43](https://github.com/chawinkn/craig-transcriber/pull/43) [`dcc601a`](https://github.com/chawinkn/craig-transcriber/commit/dcc601a1409af0de9f4fe0d9e536a8b69e6481cb) Thanks [@chawinkn](https://github.com/chawinkn)! - The "Download subtitles (.srt)" and "Download data (.json)" buttons use the page's text colour instead of dark-blue link text.

## 0.6.0

### Minor Changes

- [#40](https://github.com/chawinkn/craig-transcriber/pull/40) [`84c2206`](https://github.com/chawinkn/craig-transcriber/commit/84c22067b4904c4b9b82831e092451fe263d80f9) Thanks [@chawinkn](https://github.com/chawinkn)! - The app is now an installable package. Install it with `pip install .` (add `.[gpu]` for NVIDIA, `.[convert]` for converting Thai models), run it with `craig-transcriber` or `python -m craig_transcriber`, and convert a Thai model with `python -m craig_transcriber.convert_model pathumma`. `python main.py` and `python convert_model.py` no longer exist; the Docker image is used the same way as before.

## 0.5.1

### Patch Changes

- [#38](https://github.com/chawinkn/craig-transcriber/pull/38) [`95719ce`](https://github.com/chawinkn/craig-transcriber/commit/95719ce9c2460ace519cc413ac0be0039de9de52) Thanks [@chawinkn](https://github.com/chawinkn)! - A Line is judged by the current rules every time it is shown, so a rule change reaches Lines from older runs too. The "looks made up" tag that old runs left on correct Lines (for example "กี่หน้ากี่หน้ากี่หน้า" or "ขอบคุณครับ" in 0.1 s) is gone.

## 0.5.0

### Minor Changes

- [#37](https://github.com/chawinkn/craig-transcriber/pull/37) [`e9f1122`](https://github.com/chawinkn/craig-transcriber/commit/e9f1122b77f98723035eac93ba797bd96e902d5b) Thanks [@chawinkn](https://github.com/chawinkn)! - Each run also records where there is voice, and stretches of 2 s or more with voice but no Line show as **Missed speech** rows between the Lines, with ▶, in "worth a second look" and reached by `Alt+↓` ([#33](https://github.com/chawinkn/craig-transcriber/issues/33)).

- [#37](https://github.com/chawinkn/craig-transcriber/pull/37) [`8579daf`](https://github.com/chawinkn/craig-transcriber/commit/8579daf52083366010cebb0f510dc3226f0433d9) Thanks [@chawinkn](https://github.com/chawinkn)! - "Transcribe this part again" on a Missed speech row or a "missed speech" Line re-runs only that stretch with the step 2 settings and replaces only the Lines inside it; every other Line, tick and edit stays ([#36](https://github.com/chawinkn/craig-transcriber/issues/36)).

### Patch Changes

- [#37](https://github.com/chawinkn/craig-transcriber/pull/37) [`71b34a0`](https://github.com/chawinkn/craig-transcriber/commit/71b34a006147173dffe509f72933fea8150a32a6) Thanks [@chawinkn](https://github.com/chawinkn)! - A Line of 4 s or more with under 2 characters per second is tagged unsure with the reason "missed speech": the model swallowed what was said there ([#32](https://github.com/chawinkn/craig-transcriber/issues/32)).

- [#37](https://github.com/chawinkn/craig-transcriber/pull/37) [`cdde2cd`](https://github.com/chawinkn/craig-transcriber/commit/cdde2cd8b44471ca3e0be7b0d7d312e4d4df999d) Thanks [@chawinkn](https://github.com/chawinkn)! - A Missed speech row can be dismissed (it stays hidden until the next full run) or filled with "+ add line here" ([#34](https://github.com/chawinkn/craig-transcriber/issues/34)).

- [#37](https://github.com/chawinkn/craig-transcriber/pull/37) [`469646e`](https://github.com/chawinkn/craig-transcriber/commit/469646e1ff439252d47557902f494f4ddab35c9c) Thanks [@chawinkn](https://github.com/chawinkn)! - "Check for missed speech" finds Missed speech in projects transcribed before voice was recorded, without touching any Line, tick or edit ([#35](https://github.com/chawinkn/craig-transcriber/issues/35), [#23](https://github.com/chawinkn/craig-transcriber/issues/23)).

## 0.4.0

### Minor Changes

- [#30](https://github.com/chawinkn/craig-transcriber/pull/30) [`8ca7bbe`](https://github.com/chawinkn/craig-transcriber/commit/8ca7bbea767140eea4fb4b2bd517c83c0d758505) Thanks [@chawinkn](https://github.com/chawinkn)! - Words the model was not confident about (**Unsure words**) are underlined in the Line's text, and a Line with one is tagged unsure ([#26](https://github.com/chawinkn/craig-transcriber/issues/26)).

- [#30](https://github.com/chawinkn/craig-transcriber/pull/30) [`580cdcc`](https://github.com/chawinkn/craig-transcriber/commit/580cdcc70400c731160593fd5f1771d25289ecba) Thanks [@chawinkn](https://github.com/chawinkn)! - The unsure tag says why: "unsure word: ดองครีม", "repeated phrase", "foreign letters" or "timing". Editing a Line's text clears the tag, its reasons and its underlines ([#28](https://github.com/chawinkn/craig-transcriber/issues/28)).

- [#30](https://github.com/chawinkn/craig-transcriber/pull/30) [`0b8ca18`](https://github.com/chawinkn/craig-transcriber/commit/0b8ca1837e5967922bf09517725eeda6ab29603f) Thanks [@chawinkn](https://github.com/chawinkn)! - "Worth a second look" lists unsure Lines not yet reviewed, Thai/English Lines get their own filter, and `Alt+↓` jumps to the next unsure Line ([#27](https://github.com/chawinkn/craig-transcriber/issues/27)).

### Patch Changes

- [#31](https://github.com/chawinkn/craig-transcriber/pull/31) [`1d1cd66`](https://github.com/chawinkn/craig-transcriber/commit/1d1cd66fc7acfef1c05c488120d732ef6ce66e6f) Thanks [@chawinkn](https://github.com/chawinkn)! - The Unsure word cutoff is 0.3, set from 219 reviewed Lines of a Thai meeting: it tags 12% of Lines and catches 6 of 17 wrong ones, where the old tag caught none. The Line-level confidence rule, which caught nothing extra, is removed ([#29](https://github.com/chawinkn/craig-transcriber/issues/29), [#24](https://github.com/chawinkn/craig-transcriber/issues/24), [#22](https://github.com/chawinkn/craig-transcriber/issues/22)).

- [#30](https://github.com/chawinkn/craig-transcriber/pull/30) [`e7e7be8`](https://github.com/chawinkn/craig-transcriber/commit/e7e7be84afc650091864fba4b50ac31c9d00b72d) Thanks [@chawinkn](https://github.com/chawinkn)! - Real repetition ("กี่หน้ากี่หน้ากี่หน้า") and short Lines with odd timing ("ขอบคุณครับ" in 0.1 s) are no longer tagged as made up: a phrase must repeat 4 times, and the too-fast check needs 20+ characters ([#25](https://github.com/chawinkn/craig-transcriber/issues/25)).

- [#30](https://github.com/chawinkn/craig-transcriber/pull/30) [`dac9991`](https://github.com/chawinkn/craig-transcriber/commit/dac99910b88a1884942db170270de7a5c317032c) Thanks [@chawinkn](https://github.com/chawinkn)! - Thai word pieces that touch are underlined and named as one Unsure word ("ดองครีม", not "ดอง, ครีม").

## 0.3.1

### Patch Changes

- [#18](https://github.com/chawinkn/craig-transcriber/pull/18) [`5e743a7`](https://github.com/chawinkn/craig-transcriber/commit/5e743a7d5cf2cc15f57895501a3eded219f69003) Thanks [@chawinkn](https://github.com/chawinkn)! - Lines no longer come out one character at a time. Some models (seen with Pathumma on a noisy recording) emit a segment per piece of a word, which showed as dozens of one-character Lines; a run of tiny Lines (3 characters or fewer, under 0.6 s apart) now joins into one Line with the Line after it, up to 12 s ([#19](https://github.com/chawinkn/craig-transcriber/issues/19)).

- [#20](https://github.com/chawinkn/craig-transcriber/pull/20) [`f56328f`](https://github.com/chawinkn/craig-transcriber/commit/f56328fd4ce4914c52a167f6f667ee1c18c5ed35) Thanks [@chawinkn](https://github.com/chawinkn)! - A word cut by a pause no longer stays split across two Lines (for example `ก` / `็คือแบบว่า`): a Line that starts with a Thai vowel or mark that cannot start a word, or follows one ending in a vowel written before its consonant, joins the Line before it. Existing Lines change only when you transcribe that person again.

## 0.3.0

### Minor Changes

- [#17](https://github.com/chawinkn/craig-transcriber/pull/17) [`5454251`](https://github.com/chawinkn/craig-transcriber/commit/54542512325981374fd6dd149687cea8919a86aa) Thanks [@chawinkn](https://github.com/chawinkn)! - Whisper runs in a separate process, so a graphics card crash (seen on a 6 GB laptop GPU with little free memory) no longer stops the app. The run reports the crash and retries that person on the processor where it can, and cancelling stops the work promptly ([#13](https://github.com/chawinkn/craig-transcriber/issues/13)).

- [#9](https://github.com/chawinkn/craig-transcriber/pull/9) [`b2c6470`](https://github.com/chawinkn/craig-transcriber/commit/b2c6470f5dd0105aeed94576d6687b47be019662) Thanks [@chawinkn](https://github.com/chawinkn)! - Long Lines are split at pauses in speech, cutting at a word start or a Thai syllable edge, and kept under 12 s. The Thai models used to return Lines of up to 50 s.

### Patch Changes

- [#17](https://github.com/chawinkn/craig-transcriber/pull/17) [`cec4f43`](https://github.com/chawinkn/craig-transcriber/commit/cec4f4300062c7a49ef169ba7239625bf97befdf) Thanks [@chawinkn](https://github.com/chawinkn)! - After a crash the next run starts a fresh engine instead of reusing the dead one, and cancelling can no longer stop the wrong run.

- [#16](https://github.com/chawinkn/craig-transcriber/pull/16) [`d1ffaae`](https://github.com/chawinkn/craig-transcriber/commit/d1ffaaea0147673e7baec17a8a8b666f34a7b43b) Thanks [@chawinkn](https://github.com/chawinkn)! - Each person's saved run also records the vocabulary and the device actually used, and the time-left estimate is right for runs with several people ([#12](https://github.com/chawinkn/craig-transcriber/issues/12)).

- [#15](https://github.com/chawinkn/craig-transcriber/pull/15) [`2262c20`](https://github.com/chawinkn/craig-transcriber/commit/2262c208408d39f6c1a786d77ea49f21b443ec9f) Thanks [@chawinkn](https://github.com/chawinkn)! - The page reads the models, their sizes and whether each Thai model is installed from the app instead of keeping its own copy. A Thai model counts as installed only when all its files are there ([#11](https://github.com/chawinkn/craig-transcriber/issues/11)).

- [#14](https://github.com/chawinkn/craig-transcriber/pull/14) [`6ba8f44`](https://github.com/chawinkn/craig-transcriber/commit/6ba8f44cacda191d364693b7c758beff327b4f00) Thanks [@chawinkn](https://github.com/chawinkn)! - The unsure, TH/EN and edited tags on each Line come from the app, so the page and its filters always agree. Lines typed in by hand count as edited ([#10](https://github.com/chawinkn/craig-transcriber/issues/10)).

- [#8](https://github.com/chawinkn/craig-transcriber/pull/8) [`e6bdac7`](https://github.com/chawinkn/craig-transcriber/commit/e6bdac748f59a528b443a2b8b8a624f2c1a73ada) Thanks [@chawinkn](https://github.com/chawinkn)! - Converting a Thai model writes `preprocessor_config.json`, which newer `transformers` versions left out, so faster-whisper can load it. Re-run `python convert_model.py <name>` for a model converted before this.

- [#8](https://github.com/chawinkn/craig-transcriber/pull/8) [`5263f47`](https://github.com/chawinkn/craig-transcriber/commit/5263f4796e1fc4d021a858b88aa580312aabe179) Thanks [@chawinkn](https://github.com/chawinkn)! - Removed the silence-hallucination skip from decoding: on noisy Thai audio it dropped about 70% of real speech ([#4](https://github.com/chawinkn/craig-transcriber/issues/4), [#5](https://github.com/chawinkn/craig-transcriber/issues/5)).

## 0.2.0

### Minor Changes

- [#6](https://github.com/chawinkn/craig-transcriber/pull/6) [`3cc2903`](https://github.com/chawinkn/craig-transcriber/commit/3cc2903b2fd3c1632bc38d67d05976171b9afebf) Thanks [@chawinkn](https://github.com/chawinkn)! - Add the optional Thai models Typhoon and Pathumma. Install one with `python convert_model.py typhoon` (or `pathumma`), then choose it on the page; for mixed Thai and English speech, Pathumma does best.

- [#7](https://github.com/chawinkn/craig-transcriber/pull/7) [`4c3e147`](https://github.com/chawinkn/craig-transcriber/commit/4c3e147ddb2218dafe9ec912224a1e31d13565c0) Thanks [@chawinkn](https://github.com/chawinkn)! - Each person keeps the model, language and time of the run that made their Lines, and the People list shows it ([#1](https://github.com/chawinkn/craig-transcriber/issues/1)). Starting a run asks first when a person's Lines were corrected by hand, not only reviewed ([#2](https://github.com/chawinkn/craig-transcriber/issues/2)). Lines whose text looks made up (a repeated phrase, letters that are neither Thai nor Latin) are tagged unsure ([#3](https://github.com/chawinkn/craig-transcriber/issues/3)). Decoding blocks long repeat loops, and the vocabulary hints are also sent as hotwords ([#4](https://github.com/chawinkn/craig-transcriber/issues/4)).

### Patch Changes

- [#6](https://github.com/chawinkn/craig-transcriber/pull/6) [`61180c3`](https://github.com/chawinkn/craig-transcriber/commit/61180c3df3285f0ed60427a841eabd46abd37b46) Thanks [@chawinkn](https://github.com/chawinkn)! - Every person is ticked for transcription right after upload.

- [#7](https://github.com/chawinkn/craig-transcriber/pull/7) [`67999c4`](https://github.com/chawinkn/craig-transcriber/commit/67999c45f0f59645a197eba38e4fab277d83563b) Thanks [@chawinkn](https://github.com/chawinkn)! - The made-up text check no longer flags real speech such as `ไม่ไม่ไม่ไม่`, `555555` or Vietnamese, and its unsure tag clears once you correct the text. Deleting a Line by hand counts as touching that person, so the next run asks first.

## 0.1.0

### Minor Changes

- [`3b81b9d`](https://github.com/chawinkn/craig-transcriber/commit/3b81b9d7093360eadf222dcdea155eb27ab8a9f4) Thanks [@chawinkn](https://github.com/chawinkn)! - First version: upload a Craig multi-track recording, transcribe each person locally with faster-whisper, then listen Line by Line in the browser, correct the text and export `.txt`, `.srt` or `.json`.

- [`93e4a58`](https://github.com/chawinkn/craig-transcriber/commit/93e4a5820b17b80f996f849c08a7b797ccddc885) Thanks [@chawinkn](https://github.com/chawinkn)! - Docker image with the large-v3 model built in, and optional NVIDIA GPU support (`--build-arg GPU=1`).
