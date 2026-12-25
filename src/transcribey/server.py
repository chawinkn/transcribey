import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import diarize, installs, models, nvidia, transcribe

OK = {"ok": True}
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/inter.woff2": ("inter-latin-wght-normal.woff2", "font/woff2"),
    "/noto-sans-thai.woff2": ("noto-sans-thai-thai-wght-normal.woff2", "font/woff2"),
    "/jetbrains-mono.woff2": ("jetbrains-mono-latin-wght-normal.woff2", "font/woff2"),
}


BUSY = {"error": "Stop the transcription first"}, 400


def diarizer_env(data):
    """What the page knows about speaker splitting; disk is there when it can be deleted."""
    env = {"state": diarize.diarizer_state(data), "size": diarize.SIZE}
    if diarize.removable(data):
        env["disk"] = diarize.disk_size(data)
    return env


def update_recording(p, j, b):
    rid = b.get("id")
    changes = {k: b[k] for k in ("name", "split", "speaker") if k in b}

    def change():
        p.update_recording(rid, **changes)

    if "split" not in changes and "speaker" not in changes:
        change()
    elif not j.unless_running(rid, change):
        return BUSY
    return OK


def deleted(left):
    """The reply to a delete; "left" is the folder of an audio copy that is still there."""
    return {**OK, "left": left} if left else OK


def remove_recording(p, j, b):
    rid, left = b.get("id"), []
    if not j.unless_running(rid, lambda: left.append(p.remove_recording(rid))):
        return BUSY
    return deleted(left[0])


def add_line(p, b):
    line = (
        p.add_line_at(b.get("rec"), b.get("start"), b.get("end"))
        if "rec" in b
        else p.add_line_after(b.get("after"))
    )
    return {"line": line} if line else ({"error": "Could not add a Line there"}, 400)


def set_separate(p, b):
    on = b.get("separate")
    if not isinstance(on, bool):
        return {"error": "separate must be true or false"}, 400
    p.set_separate(on)
    return OK


def nvidia_env(data):
    return {
        "state": nvidia.state(data),
        "size": nvidia.SIZE,
        "disk": nvidia.DISK,
        "need": nvidia.NEED + installs.SPARE,
        "small_card": nvidia.small_card(),
        # files of another version, which the page can still delete
        "old": nvidia.folder(data).is_dir() and not nvidia.installed(data),
    }


# JSON POST routes: path -> (project, job, body) -> response, or (response, status code).
# Mutators return None.
POST = {
    "/api/transcribe": lambda p, j, b: j.start(b),
    "/api/cancel": lambda p, j, b: j.cancel() or OK,
    "/api/lines": lambda p, j, b: p.edit_lines(b.get("updates", [])) or OK,
    "/api/line/delete": lambda p, j, b: p.delete_line(b.get("id")) or OK,
    "/api/line/add": lambda p, j, b: add_line(p, b),
    "/api/missed/dismiss": lambda p, j, b: (
        p.dismiss_missed(b.get("rec"), b.get("start"), b.get("end")) or OK
    ),
    "/api/separate": lambda p, j, b: set_separate(p, b),
    "/api/speaker": lambda p, j, b: p.rename_speaker(b.get("id"), b.get("name")) or OK,
    "/api/speaker/merge": lambda p, j, b: p.merge_speakers(b.get("from"), b.get("into")) or OK,
    "/api/recording": update_recording,
    "/api/recording/remove": remove_recording,
    "/api/reset": lambda p, j, b: BUSY if j.running else deleted(p.reset()),
}


# JSON POST routes about downloads: path -> (installs, model name) -> why not, or None.
INSTALL_POST = {
    "/api/install": installs.Installs.add,
    "/api/install/cancel": installs.Installs.cancel,
    "/api/install/remove": installs.Installs.remove,
}


class Server(ThreadingHTTPServer):
    # on Windows, address reuse lets two programs listen on one port
    allow_reuse_address = os.name != "nt"


def make_server(host, port, project, job):
    httpd = Server((host, port), Handler)
    httpd.project, httpd.job = project, job
    # after the port is taken: a second copy that cannot start must not touch running downloads
    httpd.installs = installs.Installs(project.dir, job)
    return httpd


def stop_work(httpd, job):
    """Stop a running job and download so they clean up after themselves."""
    if job.running:
        job.cancel()
        job.wait(5)
    httpd.installs.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "Transcribey"

    project = property(lambda self: self.server.project)
    job = property(lambda self: self.server.job)

    def log_message(self, *a):
        pass

    def send_bytes(self, code, body, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        headers = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", **(extra or {})}
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj, code=200):
        self.send_bytes(
            code,
            json.dumps(obj, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def allowed(self, post=False):
        """Block DNS rebinding (odd Host) and cross-site POSTs (odd Origin); else 403."""
        ok = urlparse("//" + self.headers.get("Host", "")).hostname in (
            "127.0.0.1",
            "localhost",
            "::1",
        )
        o = self.headers.get("Origin")
        if post and o is not None:
            ok = ok and urlparse(o).netloc == self.headers.get("Host")
        if not ok:
            self.send_bytes(403, b"Forbidden", "text/plain")
        return ok

    def do_GET(self):
        if not self.allowed():
            return
        u = urlparse(self.path)
        try:
            if u.path in STATIC:
                name, ctype = STATIC[u.path]
                return self.send_bytes(
                    200,
                    (Path(__file__).parent / "static" / name).read_bytes(),
                    ctype,
                    {"Cache-Control": "public, max-age=604800"} if ctype == "font/woff2" else None,
                )
            if u.path == "/api/state":
                env = {
                    "engine": self.job.engine_cls.available(),
                    "cuda": transcribe.cuda_count(),
                    "py": sys.version.split()[0],
                    "packaged": getattr(sys, "frozen", False),
                    "nvidia": nvidia_env(self.project.dir),
                    "models": models.model_catalog(self.project.dir),
                    "diarizer": diarizer_env(self.project.dir),
                }
                kept = {
                    "notice": self.project.notice,
                    "kept_audio": self.project.kept_audio(),
                    "kept_projects": self.project.kept_projects(),
                }
                return self.send_json({**self.project.state(), **kept, "env": env})
            if u.path == "/api/installs":
                return self.send_json({"items": self.server.installs.status()})
            if u.path == "/api/status":
                return self.send_json(self.job.status())
            if u.path.startswith("/audio/"):
                return self.serve_audio(u.path[7:])
            m = re.fullmatch(r"/export\.(txt|srt|json)", u.path)
            if m:
                kind = m.group(1)
                body, ctype = self.project.export(kind)
                if ctype == "application/zip":
                    name = f"transcript-{kind}.zip"
                else:
                    name = f"transcript.{kind}"
                    body, ctype = body.encode("utf-8"), ctype + "; charset=utf-8"
                return self.send_bytes(
                    200, body, ctype, {"Content-Disposition": f'attachment; filename="{name}"'}
                )
            self.send_bytes(404, b"Not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def serve_audio(self, rid):
        a = self.project.audio(unquote(rid))
        if not a:
            return self.send_bytes(404, b"No such audio", "text/plain")
        path, mime = a
        size = path.stat().st_size
        start, end, code = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                if start > end:
                    return self.send_bytes(
                        416, b"", "text/plain", {"Content-Range": f"bytes */{size}"}
                    )
                code = 206
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def do_POST(self):
        if not self.allowed(post=True):
            return
        u = urlparse(self.path)
        try:
            if u.path == "/api/upload":
                return self.upload(parse_qs(u.query).get("name", ["audio"])[0])
            body = self.read_json()
            if u.path in INSTALL_POST:
                error = INSTALL_POST[u.path](self.server.installs, str(body.get("name")))
                r = ({"error": error}, 400) if error else OK
            elif u.path in POST:
                r = POST[u.path](self.project, self.job, body)
            else:
                return self.send_bytes(404, b"Not found", "text/plain")
            self.send_json(*(r if isinstance(r, tuple) else (r,)))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)

    def upload(self, name):
        try:
            added = self.project.add_upload(
                self.rfile, int(self.headers.get("Content-Length") or 0), unquote(name)
            )
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        self.send_json({"added": added})
