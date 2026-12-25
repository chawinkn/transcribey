"""Download one file over HTTPS, resuming a dropped connection and checking what arrived."""

import hashlib
import http.client
import socket
import ssl
import time
import urllib.error
import urllib.request

RETRIES = 3
RETRY_WAIT = 2.0
TIMEOUT = 15  # seconds without a byte count as a dropped connection


class Cancelled(Exception):
    pass


class _Refused(OSError):
    pass


def _secure(url):
    return url.startswith("https://")


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _secure(newurl):
            raise _Refused(f"refusing a redirect away from https: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check(cancelled):
    if cancelled and cancelled():
        raise Cancelled()


def download(url, dest, sha256=None, size=None, on_progress=None, cancelled=None, on_restart=None):
    """url into dest. on_progress(got, total) is called as bytes arrive; total is 0 when unknown.
    on_restart() is called before dest is emptied to begin again.
    Raises OSError with a plain message, or Cancelled."""
    if not _secure(url):
        raise OSError(f"refusing a download without https: {url}")
    opener = urllib.request.build_opener(_HttpsOnly)
    digest, got, total = hashlib.sha256(), 0, size or 0
    furthest, retries = 0, 0
    with open(dest, "wb") as f:
        while True:
            _check(cancelled)
            headers = {"Range": f"bytes={got}-"} if got else {}
            problem = answer = None
            request = urllib.request.Request(url, headers=headers)
            try:
                with opener.open(request, timeout=TIMEOUT) as r:
                    if got and r.status != 206:  # no resume: the file comes again from the start
                        if on_restart:
                            on_restart()
                        f.seek(0)
                        f.truncate()
                        digest, got = hashlib.sha256(), 0
                    elif got and not r.headers.get("Content-Range", "").startswith(f"bytes {got}-"):
                        raise _Refused("the server resumed the download at the wrong place")
                    length = int(r.headers.get("Content-Length") or 0)
                    if not size and length:
                        total = got + length
                    while True:
                        _check(cancelled)
                        try:
                            chunk = r.read1(1 << 20)
                        except (OSError, http.client.HTTPException) as e:
                            problem = e
                            break
                        if not chunk:
                            break
                        f.write(chunk)
                        digest.update(chunk)
                        got += len(chunk)
                        if size and got > size:
                            raise _Refused("the download is larger than expected")
                        if on_progress:
                            on_progress(got, total)
            except _Refused:
                raise
            except urllib.error.HTTPError as e:
                problem = answer = f"the server answered {e.code} {e.reason} for {url}"
                if e.code != 429 and e.code < 500:
                    raise OSError(answer) from None
            except urllib.error.URLError as e:
                problem = e.reason
            except (ConnectionError, socket.timeout, ssl.SSLError, http.client.HTTPException) as e:
                problem = e
            if got >= total if total else not problem:
                break
            # only new bytes count, so a restart that stops at the same place does not
            if got > furthest:
                furthest, retries = got, 0
            if retries == RETRIES:
                if answer:
                    raise OSError(answer)
                if problem and not got:
                    raise OSError(f"could not connect: {problem}")
                raise OSError(f"the download stopped early ({got} of {total} bytes)")
            retries += 1
            time.sleep(RETRY_WAIT)
    if total and got != total:
        raise OSError(f"the download has the wrong size ({got} of {total} bytes)")
    if sha256 and digest.hexdigest() != sha256:
        raise OSError("the downloaded file does not match its expected checksum")
