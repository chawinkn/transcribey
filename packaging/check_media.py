"""Compare the app's own PyAV and pause detector with the packages that they replace.

python packaging/check_media.py make FOLDER    with the official PyAV: write one short file of each
                                               format, and record how it decodes
python packaging/check_media.py check FOLDER   with the PyAV of packaging/media: decode them again,
                                               and compare; compare the pause detector with
                                               onnxruntime
python packaging/check_media.py packaged DIST  the app in DIST holds that PyAV

make and check need numpy and the transcribey package; check needs faster-whisper too."""

import hashlib
import importlib.util
import io
import pickle
import random
import statistics
import struct
import sys
import tempfile
import time
import urllib.request
import wave
import zipfile
from pathlib import Path

PACKAGING = Path(__file__).resolve().parent
TESTS = "https://raw.githubusercontent.com/SYSTRAN/faster-whisper/v1.2.1/tests/data/"
SPEECH = {
    "jfk.flac": "63a4b1e4c1dc655ac70961ffbf518acd249df237e5a0152faae9a4a836949715",
    "physicsworks.wav": "329d029898a53fcc1d79be9d38f23268704bd896c65928719e41593b1d9c5578",
}
# name: container, audio codec, sample rate, layout, video codec
FILES = {
    "flac.flac": ("flac", "flac", 48000, "stereo", None),
    "vorbis.ogg": ("ogg", "vorbis", 44100, "stereo", None),
    "opus.ogg": ("ogg", "libopus", 48000, "stereo", None),
    "flac.oga": ("ogg", "flac", 44100, "mono", None),
    "opus.opus": ("ogg", "libopus", 48000, "mono", None),
    "pcm16.wav": ("wav", "pcm_s16le", 44100, "stereo", None),
    "pcm24.wav": ("wav", "pcm_s24le", 48000, "stereo", None),
    "float.wav": ("wav", "pcm_f32le", 16000, "mono", None),
    "mulaw.wav": ("wav", "pcm_mulaw", 8000, "mono", None),
    "adpcm.wav": ("wav", "adpcm_ms", 22050, "mono", None),
    "aac.aac": ("adts", "aac", 44100, "stereo", None),
    "mp3.mp3": ("mp3", "libmp3lame", 44100, "stereo", None),
    "aac.m4a": ("ipod", "aac", 48000, "stereo", None),
    "alac.m4a": ("ipod", "alac", 44100, "stereo", None),
    "h264-aac.mp4": ("mp4", "aac", 48000, "stereo", "libx264"),
    "h264-aac.mkv": ("matroska", "aac", 48000, "stereo", "libx264"),
    "ac3.mkv": ("matroska", "ac3", 48000, "stereo", None),
    "vp8-opus.webm": ("webm", "libopus", 48000, "stereo", "libvpx"),
    "vorbis.webm": ("webm", "vorbis", 48000, "stereo", None),
    "h264-aac.mov": ("mov", "aac", 44100, "stereo", "libx264"),
    "pcm.mov": ("mov", "pcm_s16le", 48000, "stereo", None),
    "pcm.aiff": ("aiff", "pcm_s16be", 44100, "stereo", None),
    "wmav2.wma": ("asf", "wmav2", 44100, "stereo", None),
}
LONG = ("long.flac", "long.opus", "long.m4a", "long.mp3")
ZIPPED = "craig.zip"
SPEEX = "speex.ogg"
# a copy of each file that ends early, and two files that hold no audio
DAMAGED = [*(f"cut-{name}" for name in [*FILES, SPEEX]), "random.mp3", "empty.wav"]
# decoders and demuxers of the official PyAV that the app's own PyAV leaves out on purpose
LEFT_OUT = {
    "decoders": {
        "libopus": "FFmpeg's own opus decoder reads the same files",
        "anull": "decodes nothing",
    },
    "demuxers": {
        **dict.fromkeys(("rtp", "rtsp", "sap", "sdp"), "network, and the app reads files only"),
        **dict.fromkeys(("dshow", "gdigrab", "lavfi", "vfwcap"), "a device, not a file"),
    },
}


def fail(text):
    print(f"FAIL: {text}", flush=True)
    sys.exit(1)


def encode(path, container, codec, rate, layout, video, samples):
    """samples: 16-bit mono at rate."""
    import av
    import numpy as np

    with av.open(str(path), "w", format=container) as out:
        audio = out.add_stream(codec, rate=rate, layout=layout)
        if codec == "vorbis":  # FFmpeg's own encoder, the only one in the official wheel
            audio.codec_context.options = {"strict": "experimental"}
        if codec == "wmav2":
            audio.codec_context.bit_rate = 128000
        if video:
            picture = out.add_stream(video, rate=10, width=64, height=64, pix_fmt="yuv420p")
        channels = 2 if layout == "stereo" else 1
        if channels == 2:
            # a quieter right channel, so that the mix down to mono is tested
            samples = np.stack([samples, samples // 2], axis=1).reshape(-1)
        for at in range(0, len(samples), 1024 * channels):
            part = samples[at : at + 1024 * channels].reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(part, format="s16", layout=layout)
            frame.sample_rate, frame.pts = rate, at // channels
            out.mux(audio.encode(frame))
        out.mux(audio.encode(None))
        if video:
            black = np.zeros((64, 64, 3), np.uint8)
            for _ in range(len(samples) // channels * 10 // rate):
                out.mux(picture.encode(av.VideoFrame.from_ndarray(black, format="rgb24")))
            out.mux(picture.encode(None))


def signal(rate, seconds):
    """A rising tone with a little noise."""
    import numpy as np

    at = np.arange(int(rate * seconds)) / rate
    tone = np.sin(2 * np.pi * (200 + 300 * at) * at) * 0.5
    noise = np.random.default_rng(0).standard_normal(len(at)) * 0.02
    return ((tone + noise) * 20000).astype(np.int16)


def ogg_page(number, packet, flags, position):
    """One page of an Ogg file that holds one packet of fewer than 255 bytes."""
    head = struct.pack("<4sBBqIIIBB", b"OggS", 0, flags, position, 1, number, 0, 1, len(packet))
    page = bytearray(head + packet)
    crc = 0
    for byte in page:
        crc ^= byte << 24
        for _ in range(8):
            crc = (crc << 1 ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
    struct.pack_into("<I", page, 22, crc)
    return bytes(page)


def write_speex(path):
    """Three seconds of noise as Speex. PyAV can't encode Speex, so this writes the file itself:
    the two headers, then 20 ms frames of the 8 kbit/s mode with random settings."""
    header = struct.pack(
        "<8s20s13i", b"Speex   ", b"1.2", 1, 80, 8000, 0, 4, 1, -1, 160, 0, 1, 0, 0, 0
    )
    pages = [ogg_page(0, header, 2, 0), ogg_page(1, bytes(8), 0, 0)]
    noise = random.Random(0)
    for number in range(150):
        # a narrowband frame (0) of mode 3 (0011), then its 155 bits
        frame = (0b00011 << 155 | noise.getrandbits(155)).to_bytes(20, "big")
        flags = 4 if number == 149 else 0
        pages.append(ogg_page(number + 2, frame, flags, 160 * (number + 1)))
    path.write_bytes(b"".join(pages))


def names():
    """The audio decoders and the demuxers of the installed PyAV."""
    import av

    decoders, demuxers = set(), set()
    for name in av.codecs_available:
        try:
            codec = av.Codec(name, "r")
        except ValueError:  # an encoder only
            continue
        if codec.type == "audio":
            decoders.add(codec.name)
    for name in av.formats_available:
        found = av.ContainerFormat(name).input
        if found:
            demuxers.add(found.name)
    return {"decoders": decoders, "demuxers": demuxers}


def compare_names(official):
    bad = []
    for kind, found in names().items():
        missing = official[kind] - found
        print(f"{kind}: official {len(official[kind])}, ours {len(found)}")
        print(f"{kind} left out: {', '.join(sorted(missing))}")
        unwanted = sorted(missing - LEFT_OUT[kind].keys())
        if unwanted:
            bad.append(f"{kind} missing from the app's PyAV: {', '.join(unwanted)}")
    if bad:
        fail("; ".join(bad))


def check_versions():
    spec = importlib.util.spec_from_file_location("build", PACKAGING / "media" / "build.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    pinned = (PACKAGING / "media" / "reference.txt").read_text().split()
    if f"av=={build.AV}" not in pinned:
        fail(f"reference.txt does not pin av=={build.AV}, the version that build.py builds")


def speech(folder):
    """The real recordings, downloaded once."""
    found = []
    for name, sha256 in SPEECH.items():
        path = folder / name
        if not path.is_file():
            with urllib.request.urlopen(TESTS + name, timeout=60) as reply:
                path.write_bytes(reply.read())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != sha256:
            fail(f"{name} has SHA-256 {digest}")
        found.append(path)
    return found


def damage(folder):
    for name in [*FILES, SPEEX]:
        content = (folder / name).read_bytes()
        (folder / f"cut-{name}").write_bytes(content[: len(content) * 6 // 10])
    (folder / "random.mp3").write_bytes(random.Random(0).randbytes(65536))
    (folder / "empty.wav").write_bytes(b"")


def make_files(folder):
    import numpy as np

    from transcribey.transcribe import WhisperEngine

    folder.mkdir(parents=True, exist_ok=True)
    for name, (container, codec, rate, layout, video) in FILES.items():
        encode(folder / name, container, codec, rate, layout, video, signal(rate, 3))
    write_speex(folder / SPEEX)
    damage(folder)
    with zipfile.ZipFile(folder / ZIPPED, "w") as archive:
        archive.write(folder / "flac.flac", "1-name.flac")
    # 30 minutes of real speech, to time the decoding
    real = np.concatenate([WhisperEngine.load_audio(path) for path in speech(folder)])
    real = np.tile((real * 32767).astype(np.int16), 1 + 16000 * 1800 // len(real))[: 16000 * 1800]
    for name, container, codec in (
        ("long.flac", "flac", "flac"),
        ("long.opus", "ogg", "libopus"),
        ("long.m4a", "ipod", "aac"),
        ("long.mp3", "mp3", "libmp3lame"),
    ):
        encode(folder / name, container, codec, 16000, "mono", None, real)


def split_audio(path, folder):
    """The audio that the app gives to the speaker splitting."""
    import numpy as np

    from transcribey.diarize import _write_wav

    wav = folder / "speakers.wav"
    _write_wav(path, wav, lambda: False)
    with wave.open(str(wav)) as file:
        return np.frombuffer(file.readframes(file.getnframes()), np.int16)


def decode(path, folder):
    """What the app reads from a file: the audio for Whisper, the length, and the audio for the
    speaker splitting."""
    from transcribey.project import probe_duration
    from transcribey.transcribe import WhisperEngine

    audio = WhisperEngine.load_audio(path)
    return audio, probe_duration(path), split_audio(path, folder)


def outcome(read, *args):
    """The audio, or the error: both are results for a damaged file."""
    try:
        return read(*args)
    except Exception as e:
        return f"{type(e).__name__}: {e}"


def damaged_results(folder):
    from transcribey.project import probe_duration
    from transcribey.transcribe import WhisperEngine

    return {
        name: (
            probe_duration(folder / name),
            outcome(WhisperEngine.load_audio, folder / name),
            outcome(split_audio, folder / name, folder),
        )
        for name in DAMAGED
    }


def results(folder):
    from transcribey.project import Project

    found = {name: decode(folder / name, folder) for name in [*FILES, SPEEX, *SPEECH]}
    with tempfile.TemporaryDirectory() as data:
        project = Project(data)
        content = (folder / ZIPPED).read_bytes()
        project.add_upload(io.BytesIO(content), len(content), ZIPPED)
        extracted = [p for p in Path(data).rglob("*.flac")]
        if len(extracted) != 1:
            fail(f"the zip gave {extracted}")
        found[ZIPPED] = decode(extracted[0], folder)
        del project  # it holds the lock file open, and Windows then can't delete the folder
    return found


def time_decoding(folder):
    from transcribey.transcribe import WhisperEngine

    times = {}
    for name in LONG:
        WhisperEngine.load_audio(folder / name)  # the first read is from the disk
        runs = []
        for _ in range(3):
            began = time.perf_counter()
            WhisperEngine.load_audio(folder / name)
            runs.append(time.perf_counter() - began)
        times[name] = runs
    return times


def shown(runs):
    return f"{', '.join(f'{t:.2f}' for t in runs)} (median {statistics.median(runs):.2f})"


def make(folder):
    check_versions()
    make_files(folder)
    reference = {
        "names": names(),
        "files": results(folder),
        "damaged": damaged_results(folder),
        "times": time_decoding(folder),
    }
    (folder / "reference.pickle").write_bytes(pickle.dumps(reference))
    print(f"recorded {len(reference['files'])} files")


def same_length(seconds, expected):
    if seconds is None or expected is None:
        return seconds is expected
    return abs(seconds - expected) <= 0.001


def compare_damaged(found, reference):
    """What differs; an error must have the same text."""
    import numpy as np

    bad = []
    for name, (seconds, *sounds) in found.items():
        old_seconds, *old_sounds = reference[name]
        if not same_length(seconds, old_seconds):
            bad.append(f"{name}: length {seconds}, expected {old_seconds}")
        line = [f"length {seconds}"]
        for use, sound, old, scale in zip(("whisper", "speakers"), sounds, old_sounds, (32768, 1)):
            result = sound if isinstance(sound, str) else f"{len(sound)} samples"
            expected = old if isinstance(old, str) else f"{len(old)} samples"
            line.append(f"{use}: {result}")
            if result != expected:
                bad.append(f"{name}, {use}: {result}, expected {expected}")
            elif not isinstance(sound, str):
                difference = np.abs(sound.astype(float) - old).max() * scale
                if difference > 2:
                    bad.append(f"{name}, {use}: the sound differs by {difference}")
        print(f"{name}: {'; '.join(line)}")
    return bad


def compare_files(folder):
    import av
    import numpy as np

    reference = pickle.loads((folder / "reference.pickle").read_bytes())
    print(f"FFmpeg {av.ffmpeg_version_info}")
    compare_names(reference["names"])  # first: a missing decoder also stops the decoding below
    found, bad = results(folder), []
    print(f"{'file':20} {'seconds':>8} {'samples':>9} {'largest difference (of 32768)':>30}")
    for name, (audio, seconds, split) in found.items():
        old_audio, old_seconds, old_split = reference["files"][name]
        if len(audio) != len(old_audio) or len(split) != len(old_split):
            bad.append(f"{name}: {len(audio)} samples, expected {len(old_audio)}")
            continue
        difference = max(
            np.abs(audio - old_audio).max() * 32768,
            np.abs(split.astype(int) - old_split).max(),
        )
        print(f"{name:20} {len(audio) / 16000:8.3f} {len(audio):9} {difference:30.0f}")
        # float decoders may round the last bit in another way with another compiler
        if difference > 2 or not np.abs(audio).max() > 0.05:
            bad.append(f"{name}: the sound differs by {difference}")
        if not same_length(seconds, old_seconds):
            bad.append(f"{name}: length {seconds}, expected {old_seconds}")
    bad += compare_damaged(damaged_results(folder), reference["damaged"])
    for name, runs in time_decoding(folder).items():
        print(f"decode 30 min {name}: official {shown(reference['times'][name])}")
        print(f"decode 30 min {name}: ours     {shown(runs)}")
    if bad:
        fail("; ".join(bad))


def compare_pause_detector(folder):
    """The pause detector of the packaged app and onnxruntime, on real speech."""
    import numpy as np
    from faster_whisper import vad

    from transcribey.transcribe import WhisperEngine

    spec = importlib.util.spec_from_file_location("pauses", PACKAGING / "pause_detector.py")
    ours = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ours)
    model = vad.get_vad_model()
    theirs = model.session
    sessions = {
        "onnxruntime": theirs,
        "numpy": ours.InferenceSession(vad.get_assets_path() + "/silero_vad_v6.onnx"),
    }
    real = [WhisperEngine.load_audio(path) for path in speech(folder)]
    noise = np.random.default_rng(1).standard_normal(16000 * 60).astype(np.float32)
    cases = {path: audio for path, audio in zip(SPEECH, real)}
    for level in (0.002, 0.02, 0.1):  # noise and quiet speech bring values near the threshold
        for name, audio in zip(SPEECH, real):
            part = audio[: len(noise)]
            cases[f"{name} + noise {level}"] = part + noise[: len(part)] * level
            cases[f"{name} quiet + noise {level}"] = part * 0.05 + noise[: len(part)] * level
    cases["30 minutes"] = WhisperEngine.load_audio(folder / "long.flac")
    options = vad.VadOptions(min_silence_duration_ms=500)  # as the app sets it
    worst = 0.0
    for name, audio in cases.items():
        padded = np.pad(audio, (0, 512 - len(audio) % 512))
        probabilities, stamps, times = {}, {}, {}
        for kind, session in sessions.items():
            model.session = session
            times[kind] = []
            for _ in range(3 if name == "30 minutes" else 1):
                began = time.perf_counter()
                probabilities[kind] = model(padded)
                times[kind].append(time.perf_counter() - began)
            stamps[kind] = vad.get_speech_timestamps(audio, options)
        difference = np.abs(probabilities["numpy"] - probabilities["onnxruntime"]).max()
        worst = max(worst, difference)
        same = stamps["numpy"] == stamps["onnxruntime"]
        print(
            f"pauses, {name}: {len(stamps['numpy'])} parts with voice, "
            f"{'same' if same else 'DIFFERENT'}; largest probability difference {difference:.1e}"
        )
        if name == "30 minutes":
            for kind, runs in times.items():
                print(f"pauses, 30 minutes with {kind}: {shown(runs)}")
        if not same or difference > 1e-3:
            fail(f"the pause detector differs on {name}")
    model.session = theirs


def packaged(dist):
    """Every compiled file of PyAV in the app is one of the installed wheel."""
    import av

    site = Path(av.__file__).resolve().parents[1]
    files = [*dist.glob("_internal/av*/**/*.dll"), *dist.glob("_internal/av*/**/*.pyd")]
    if not files:
        fail(f"no PyAV in {dist}")
    for path in files:
        source = site / path.relative_to(dist / "_internal")
        if not source.is_file() or source.read_bytes() != path.read_bytes():
            fail(f"{path} is not the file of the installed wheel")
    size = sum(path.stat().st_size for path in files)
    print(f"{len(files)} PyAV files, {size / 2**20:.1f} MB: {', '.join(p.name for p in files)}")
    unwanted = [p.name for p in files if any(x in p.name for x in ("x264", "x265", "SvtAv1"))]
    if unwanted:
        fail(f"video encoders in the app: {unwanted}")
    license = dist / "_internal/licenses/av/licenses/FFmpeg/COPYING.LGPLv2.1"
    if not license.is_file():
        fail(f"{license} is missing")
    if list(dist.glob("_internal/onnxruntime*")):
        fail("onnxruntime is in the app")


def main():
    commands = {
        "make": make,
        "check": lambda folder: (
            check_versions(),
            compare_files(folder),
            compare_pause_detector(folder),
        ),
        "packaged": packaged,
    }
    if len(sys.argv) != 3 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    commands[sys.argv[1]](Path(sys.argv[2]))


if __name__ == "__main__":
    main()
