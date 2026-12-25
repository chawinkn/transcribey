"""Build PyAV for the Windows app against an FFmpeg that only reads media and decodes audio, under
the LGPL. The official PyAV wheel holds a full GPL FFmpeg with video encoders that the app never
calls. Python and Docker installs keep the official wheel.

For Windows with Python 3.12, from a Visual Studio x64 command prompt, with MSYS2 in C:\\msys64:
    python packaging/media/build.py
The wheel and the two source archives that it was built from are left in build/media/dist. After a
security update of FFmpeg or PyAV, change the version and the SHA-256 below."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

FFMPEG = "9.1"  # the version in the official wheel of this PyAV
FFMPEG_SHA256 = "1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
FFMPEG_URL = f"https://ffmpeg.org/releases/ffmpeg-{FFMPEG}.tar.xz"
AV = "19.1.0"
AV_SHA256 = "ad3b5d28670c1fe1ea8d4754f723ed9a05748fc882ff1af41455c9c76e6262b8"
AV_URL = (
    "https://files.pythonhosted.org/packages/63/8f/"
    f"2fde0455ca6da60fbb9a6f0e0d6b90f969ebd017207ffe83f4b5991513aa/av-{AV}.tar.gz"
)
NASM = "3.01"
NASM_SHA256 = "e0ba5157007abc7b1a65118a96657a961ddf55f7e3f632ee035366dfce039ca4"
NASM_URL = f"https://www.nasm.us/pub/nasm/releasebuilds/{NASM}/win64/nasm-{NASM}-win64.zip"

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "build" / "media-work"
OUT = ROOT / "build" / "media" / "dist"
MSYS = Path(r"C:\msys64\usr\bin")
# allcodecs.c declares these audio decoders among the video ones
EARLY_AUDIO = (
    "comfortnoise", "dvaudio", "eightsvx_exp", "eightsvx_fib", "rka", "s302m", "speex",
)  # fmt: skip

# Every demuxer and parser stays, so that the app opens the same files as before.
CONFIGURE = [
    "--toolchain=msvc",
    "--prefix=../prefix",
    "--enable-shared",
    "--disable-static",
    "--disable-autodetect",  # no outside library, so nothing under the GPL
    "--enable-w32threads",
    "--disable-programs",
    "--disable-doc",
    "--disable-debug",
    "--disable-network",
    "--disable-hwaccels",
    "--disable-indevs",
    "--disable-outdevs",
    "--disable-encoders",
    "--disable-muxers",
    "--disable-decoders",
    "--disable-filters",
    # PyAV's resampler is a filter graph of these
    "--enable-filter=abuffer,abuffersink,aformat,aresample",
]


def download(url, sha256):
    path = WORK / url.rpartition("/")[2]
    if not path.is_file():
        print(f"downloading {url}", flush=True)
        request = urllib.request.Request(url, headers={"User-Agent": "build"})
        with urllib.request.urlopen(request, timeout=300) as reply:
            path.write_bytes(reply.read())
    found = hashlib.sha256(path.read_bytes()).hexdigest()
    if found != sha256:
        path.unlink()
        sys.exit(f"{path.name} has SHA-256 {found}, expected {sha256}")
    return path


def unpack(path):
    with tarfile.open(path) as archive:
        archive.extractall(WORK, filter="data")
    return WORK / path.name.split(".tar")[0]


def run(args, **kw):
    print(f"> {' '.join(map(str, args))}", flush=True)
    subprocess.run(args, check=True, **kw)


def audio_decoders(source):
    """The names of every audio decoder that FFmpeg holds itself."""
    codecs = (source / "libavcodec" / "allcodecs.c").read_text("utf-8")
    audio = codecs.split("/* audio codecs */")[1].split("/* subtitles */")[0]
    return [*EARLY_AUDIO, *re.findall(r"\bff_(\w+)_decoder\b", audio)]


def build_ffmpeg():
    source = unpack(download(FFMPEG_URL, FFMPEG_SHA256))
    with zipfile.ZipFile(download(NASM_URL, NASM_SHA256)) as archive:
        archive.extractall(WORK)
    # the compiler's folder comes first: MSYS2 has its own program named link
    compiler = Path(shutil.which("cl") or sys.exit("run this from a Visual Studio command prompt"))
    path = os.pathsep.join(
        [str(compiler.parent), str(WORK / f"nasm-{NASM}"), str(MSYS), os.environ["PATH"]]
    )
    env = {**os.environ, "PATH": path}
    run([MSYS / "pacman.exe", "-S", "--noconfirm", "--needed", "make", "diffutils"], env=env)
    options = [*CONFIGURE, f"--enable-decoder={','.join(audio_decoders(source))}"]
    bash = [MSYS / "bash.exe", "-c"]
    try:
        run([*bash, './configure "$@"', "configure", *options], cwd=source, env=env)
    except subprocess.CalledProcessError:
        print((source / "ffbuild" / "config.log").read_text(errors="replace")[-4000:])
        raise
    config = (source / "config.h").read_text("utf-8")
    if "#define CONFIG_GPL 0" not in config or "#define CONFIG_NONFREE 0" not in config:
        sys.exit("this FFmpeg would not be under the LGPL")
    run([*bash, f"make -j{os.cpu_count()} && make install"], cwd=source, env=env)
    prefix = WORK / "prefix"
    (prefix / "lib").mkdir(exist_ok=True)
    for library in (prefix / "bin").glob("*.lib"):  # where PyAV's build looks for them
        shutil.copy(library, prefix / "lib")
    return source, prefix, options


def add_licenses(av, ffmpeg, options):
    """Put FFmpeg's license in the wheel; the app's build copies every license of a wheel."""
    folder = av / "FFmpeg"
    folder.mkdir(exist_ok=True)
    for name in ("COPYING.LGPLv2.1", "LICENSE.md"):
        shutil.copy(ffmpeg / name, folder / name)
    (folder / "SOURCE.txt").write_text(
        f"The FFmpeg libraries are built from unchanged FFmpeg {FFMPEG}, under the LGPL 2.1+.\n"
        f"Source: {FFMPEG_URL}\nSHA-256: {FFMPEG_SHA256}\n"
        "The source archive is also attached to each release of Transcribey.\n"
        "You can replace the DLL files with your own build of the same source.\n"
        f"Build script: packaging/media/build.py in https://github.com/chawinkn/transcribey\n"
        f"Configure options: {' '.join(options)}\n",
        "utf-8",
    )
    project = av / "pyproject.toml"
    text = project.read_text("utf-8")
    old = 'license-files = ["LICENSE.txt", "AUTHORS.rst"]'
    if old not in text:
        sys.exit("PyAV's pyproject.toml lists its license files in a new way")
    project.write_text(text.replace(old, old[:-1] + ', "FFmpeg/*"]'), "utf-8")


def build_av(ffmpeg, prefix, options):
    av = unpack(download(AV_URL, AV_SHA256))
    add_licenses(av, ffmpeg, options)
    venv = WORK / "venv"
    run([sys.executable, "-m", "venv", venv])
    python = venv / "Scripts" / "python.exe"
    requirements = Path(__file__).with_name("requirements.txt")
    run([python, "-m", "pip", "install", "-q", "--require-hashes", "-r", requirements])
    run([python, "setup.py", "-q", "bdist_wheel", f"--ffmpeg-dir={prefix.as_posix()}"], cwd=av)
    wheel = next((av / "dist").glob("*.whl"))
    shutil.rmtree(OUT, ignore_errors=True)
    run([python, "-m", "delvewheel", "repair", "--add-path", prefix / "bin", "-w", OUT, wheel])


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    build_av(*build_ffmpeg())
    # a release attaches the exact source that it was built from
    for url, sha256 in ((FFMPEG_URL, FFMPEG_SHA256), (AV_URL, AV_SHA256)):
        shutil.copy(download(url, sha256), OUT)


if __name__ == "__main__":
    main()
