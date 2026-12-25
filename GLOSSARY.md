# Transcribey

Turns audio into a reviewed, per-speaker transcript, entirely on the user's machine. Craig multi-track recordings are one input.

## Language

**Recording**:
One uploaded audio file and the Lines transcribed from it. By default the whole Recording is one Speaker.
_Avoid_: Track, file (as the name of the concept)

**Separate conversations**:
A project setting for Recordings that were not made at the same time. Lines keep the order of their Recordings, and a download has one file per Recording. Without it, all Recordings are one conversation and their Lines mix by time.
_Avoid_: Separate mode, split (that finds the Speakers inside one Recording)

**Speaker**:
One person, together with the Lines they say. A Speaker may talk in several Recordings, and a Recording that is Split may hold several Speakers.
_Avoid_: Person, participant (as the name of the concept), track

**Split** (of a Recording):
Set to hold several people, so that a transcription run finds who speaks when and gives each voice its own Speaker. The feature is "speaker splitting".
_Avoid_: Diarization (except in the model's name), separation

**Turn**:
A stretch of a Split Recording that speaker splitting gives to one Speaker, with its start and end time. Turns can overlap.
_Avoid_: Segment, cluster (as the name of the concept)

**Line**:
One short stretch of a Speaker's speech, with its start and end time and its text, that the user listens to and corrects on its own.
_Avoid_: Segment (that is the model's raw output, which may cover many Lines), sentence, utterance

**Unsure** (of a Line):
Tagged for a second look, with the reason shown: the Line has an Unsure word, or its text looks made up (a phrase repeated over and over, letters that are neither Thai nor Latin, or far more text than its time allows), or it is Missed speech (far too little text for its length). A Line stops being unsure once the user edits its text; once it is reviewed, the page no longer shows it as unsure. The "unsure" filter, the unsure count and `Alt+↓` list the unsure Lines not reviewed yet, plus Missed speech rows.
_Avoid_: Suspect, low confidence, to check, worth a second look

**Unsure word**:
A word in a Line that the model was not confident about, underlined so the user checks it first.
_Avoid_: Weak word, low-probability word

**Missed speech**:
A stretch of a Recording where someone spoke but no Line holds the words: either no Line covers it, or a Line covers it with far too little text for its length.
_Avoid_: Gap (that also means real silence between Lines), dropped Line

**Speech model**:
The Whisper model that a transcription run uses. The page lists general models and Thai models, each with a quality rating.
_Avoid_: Quality (that is the rating, not the model), engine

**Thai model**:
A Whisper model fine-tuned for Thai, offered as an optional alternative to the general Whisper models. Some are converted on this machine after the download.
_Avoid_: Fine-tuned model, custom model

**NVIDIA files**:
The libraries from NVIDIA that the Windows app downloads to use an NVIDIA graphics card. They are not part of the setup file.
_Avoid_: CUDA, GPU files, drivers (the driver is separate, and comes with the card)

**Installed** (of a Speech model, speaker splitting, or the NVIDIA files):
Present on this machine and ready to use. A listed Speech model that is not installed cannot be chosen for a transcription run, and a full run that includes a Split Recording cannot start until speaker splitting is installed.
_Avoid_: Downloaded, converted
