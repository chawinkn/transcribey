"""Reading a Recording's audio. We decode ourselves because some PyAV versions break
faster-whisper's own loader."""

import os

from .project import hms


class BadAudio(Exception):
    """A Recording's audio cannot be read; the message says why, to the user. It ends nothing but
    that Recording."""


def frames(path):
    """The audio as 16 kHz mono 16-bit frames. BadAudio also when it breaks off part way, so that
    part of a Recording never passes for all of it."""
    import av

    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    read = 0
    try:
        open(path, "rb").close()
    except OSError as e:  # only here: PyAV raises such errors for a damaged file too
        raise BadAudio(f"The file could not be opened ({e.strerror}).") from e
    try:
        with av.open(str(path)) as c:
            for frame in c.decode(c.streams.audio[0]):
                for f in resampler.resample(frame):
                    read += f.samples
                    yield f
        for f in resampler.resample(None) or []:
            read += f.samples
            yield f
    except MemoryError:  # the computer's fault, not the file's
        raise
    except Exception as e:
        if read >= 16000:  # under a second is noise in a file that is not audio
            raise BadAudio(
                f"The file is damaged or incomplete after {hms(read / 16000)}. "
                "Add a complete copy of it."
            ) from e
        read = 0
    if not read:
        if os.path.isfile(path) and not os.path.getsize(path):
            raise BadAudio("The file is empty.")
        raise BadAudio("No audio could be read. The file is damaged, or it is not audio.")
