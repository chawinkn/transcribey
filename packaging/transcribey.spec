# pyinstaller packaging/transcribey.spec (from the repository root; needs pip install ".[desktop]")
import sys
from importlib import metadata
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

root = Path(SPECPATH).parent

a = Analysis(
    [str(root / "packaging" / "launch.py")],
    datas=collect_data_files("transcribey", includes=["static/*"])
    + collect_data_files("faster_whisper"),
    binaries=collect_dynamic_libs("ctranslate2"),
    hiddenimports=["ctranslate2.converters.transformers"],
    # stands in for onnxruntime, which only ran the pause detector
    runtime_hooks=[str(root / "packaging" / "pause_detector.py")],
    excludes=[
        "onnxruntime",
        "torch",
        "transformers",
        "tkinter",
        "hf_xet",  # huggingface_hub downloads over HTTPS without it
        "setuptools",
        "sqlite3",  # only filelock's read-write lock uses it, and the app takes no such lock
        "_sqlite3",
    ],
)


def unused(name):
    """CTranslate2 loads cuDNN only for a graphics card, which the app does not use. The others
    are pywebview's files for Android and for Windows on other processors."""
    path = Path(name).as_posix().lower()
    return path.rpartition("/")[2].startswith("cudnn") or path.endswith(
        (
            "pywebview-android.jar",
            "win-arm64/native/webview2loader.dll",
            "win-x86/native/webview2loader.dll",
            "clr_loader/ffi/dlls/x86/clrloader.dll",
        )
    )


for toc in (a.binaries, a.datas):
    toc[:] = [entry for entry in toc if not unused(entry[0])]


def licenses():
    """The license files of every distribution in the bundle, and a list of those without one."""
    owners = {
        Path(dist.locate_file(file)).resolve(): dist
        for dist in metadata.distributions()
        for file in dist.files or []
    }
    bundled = {
        dist.metadata["Name"]: dist
        for _, source, _ in [*a.pure, *a.scripts, *a.binaries, *a.datas]
        if source and (dist := owners.get(Path(source).resolve()))
    }
    found, others = [], []
    for name, dist in sorted(bundled.items()):
        texts = [
            file
            for file in dist.files
            if file.parts[0].endswith(".dist-info")
            and any(word in str(file).upper() for word in ("LICENSE", "LICENCE", "COPYING", "NOTICE"))
        ]
        for file in texts:
            dest = Path("licenses", name, *file.parts[1:])
            found.append((str(dest), str(dist.locate_file(file)), "DATA"))
        if not texts:
            meta = dist.metadata
            page = meta["Home-page"] or ", ".join(meta.get_all("Project-URL") or [])
            declared = meta["License-Expression"] or meta["License"]
            others.append(f"{name} {dist.version}\nLicense: {declared}\n{page}\n")
    listed = Path(workpath, "OTHERS.txt")
    listed.write_text("\n".join(others), "utf-8")
    found.append(("licenses/OTHERS.txt", str(listed), "DATA"))
    for dest, path in (
        ("licenses/LICENSE", root / "LICENSE"),
        ("licenses/Python/LICENSE.txt", Path(sys.base_prefix, "LICENSE.txt")),
    ):
        if path.is_file():
            found.append((dest, str(path), "DATA"))
    return found


a.datas += licenses()
exe = EXE(
    PYZ(a.pure),
    a.scripts,
    [("X utf8", None, "OPTION")],  # the converter writes the vocabulary in the default encoding
    exclude_binaries=True,
    name="Transcribey",
    console=False,
    upx=False,
    icon=str(root / "packaging" / "icon.ico"),
)
COLLECT(exe, a.binaries, a.datas, name="Transcribey", upx=False)
