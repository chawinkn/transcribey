"""Transcribey: run `transcribey` or `python -m transcribey`, see README.md."""

import argparse
import os
import signal
import sys
import threading
import webbrowser
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

from . import server, transcribe
from .project import FolderInUse, Project, remove_split_audio


def _interrupt(*_):
    raise KeyboardInterrupt


def serve(httpd, job):
    """Serve until Ctrl+C, SIGTERM or SIGHUP, then stop a running job and download so they clean
    up after themselves."""
    stops = [signal.SIGTERM]
    # an ignored SIGHUP is nohup's doing and stays ignored
    if hasattr(signal, "SIGHUP") and signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        stops.append(signal.SIGHUP)
    try:
        for number in stops:
            signal.signal(number, _interrupt)
        httpd.serve_forever()
    except KeyboardInterrupt:
        for number in [signal.SIGINT, *stops]:
            signal.signal(number, signal.SIG_IGN)
        server.stop_work(httpd, job)
        print("\nBye.")


def main():
    ap = argparse.ArgumentParser(prog="transcribey", description="Transcribey")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument(
        "--host", default="127.0.0.1", help="address to listen on (0.0.0.0 inside a container)"
    )
    ap.add_argument(
        "--data",
        default="transcribey_work",
        help="folder where audio copies and your work are kept",
    )
    ap.add_argument(
        "--no-browser", action="store_true", help="do not open the browser automatically"
    )
    args = ap.parse_args()
    transcribe.add_nvidia_dll_dirs()
    data = Path(args.data).resolve()
    try:
        proj = Project(data)
    except FolderInUse as e:
        sys.exit(f"{e} To run two at once, give each its own folder with --data.")
    except OSError as e:
        sys.exit(
            f"Could not open the data folder {data} ({e}). "
            "Check that you can read and write it, then start Transcribey again."
        )
    job = transcribe.Job(proj)
    try:
        httpd = server.make_server(args.host, args.port, proj, job)
    except OSError as e:
        sys.exit(
            f"Could not start on port {args.port} ({e}). "
            f"Another program may be using it; try --port {args.port + 1}"
        )
    remove_split_audio(proj.dir)
    url = f"http://127.0.0.1:{args.port}"
    print(
        f"\nTranscribey is running at {url}\n"
        f"Your work is saved in: {proj.dir}\nPress Ctrl+C to quit.\n"
    )
    if not transcribe.WhisperEngine.available():
        print("NOTE: faster-whisper is not installed yet. Run:  pip install faster-whisper\n")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    serve(httpd, job)


if __name__ == "__main__":
    main()
