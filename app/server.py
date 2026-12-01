"""
The local web server.

Runs on your own machine and serves one page to your own browser. Nothing is
uploaded anywhere: the "upload" is a copy from one folder on your disk to
another, which is why it is instant.

Built on Python's own `http.server` rather than a web framework. That is a
deliberate trade: the code here is a little longer, but installing this on
someone else's laptop needs no extra packages beyond what the engine already
uses, and there is no framework version to go stale.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import unicodedata
from urllib.parse import parse_qs, quote, unquote, urlparse

import generate_video as gv
from app.batch import BatchItem, render_batch, zip_results
from app.inspector import inspect_audio, is_image
from app.jobs import JobStore
from app.multipart import ParseError, parse_multipart
from app.render_service import RenderRequest, RenderService
from app.saving import FilesExist, SaveError, save_files

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Refuse anything larger than this. The whole body is held in memory while it
# is parsed, and parsing copies it, so the real peak is a few times this number
# — which is why the cap is well above a normal track but nowhere near a
# gigabyte. Real files are 5-50MB.
MAX_UPLOAD_BYTES = 100 * 1024 * 1024      # 100 MB
MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024   # a track sent straight to disk: 2GB
KEEP_TRACKS_BYTES = 2 * 1024 * 1024 * 1024   # tracks kept between runs: a few months' worth
LOUDNESS = -14.0      # LUFS, for "Even volume": what DFI's videos are mixed to
MAX_OPEN_RANGE = 16 * 1024 * 1024         # most sent for one "to the end" request


def app_version() -> str:
    """Which version of the app is on disk (its git commit), or "" if that can't be told."""
    try:
        result = subprocess.run(["git", "-C", REPO_DIR, "rev-parse", "HEAD"],
                                capture_output=True, text=True, timeout=5)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _disposition(kind: str, filename: str) -> str:
    """
    The header that names a downloaded file.

    HTTP headers only carry Latin-1, so a name like "Mike’s Łukasz" would kill
    the connection. Send a plain-ASCII stand-in, plus the real name encoded the
    standard way (RFC 6266), which every current browser uses instead.
    """
    plain = unicodedata.normalize("NFKD", filename.replace("’", "'").replace("–", "-"))
    plain = plain.encode("ascii", "ignore").decode().replace('"', "'") or "download"
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{quote(filename, safe='')}"


class _Handler(BaseHTTPRequestHandler):
    server_version = "DFIVideoMaker/1.0"
    protocol_version = "HTTP/1.1"

    # -- plumbing ---------------------------------------------------------
    def log_message(self, fmt, *args):      # quieter than the default
        if self.server.verbose:
            super().log_message(fmt, *args)

    def _send_file(self, path: str, content_type: str, filename: str,
                   disposition: str = "inline") -> None:
        """
        Send a file, honouring a Range request.

        Video needs this. Safari refuses to play media from a server that does
        not support ranges, and no browser can seek without it — the preview
        player would just sit there blank.
        """
        size = os.path.getsize(path)
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": _disposition(disposition, filename),
        }
        start, end = 0, size - 1
        status = 200

        raw_range = self.headers.get("Range", "")
        if raw_range.startswith("bytes="):
            spec = raw_range[len("bytes="):].split(",")[0].strip()
            first, _, last = spec.partition("-")
            try:
                if first:
                    start = int(first)
                    # "From here to the end" of a 17GB camera file can't be one
                    # reply: send a piece, and the browser asks for the next.
                    end = int(last) if last else start + MAX_OPEN_RANGE - 1
                elif last:                       # "bytes=-500" = the last 500
                    start = max(0, size - int(last))
                else:
                    raise ValueError
            except ValueError:
                start, end = 0, size - 1
            else:
                if start >= size or start > end:
                    return self._send(
                        416, b"", "text/plain",
                        {"Content-Range": f"bytes */{size}"})
                end = min(end, size - 1)
                status = 206
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"

        # Sent a megabyte at a time, so a huge file never sits in memory whole.
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command == "HEAD":
            return
        remaining = end - start + 1
        try:
            with open(path, "rb") as handle:
                handle.seek(start)
                while remaining > 0:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except OSError:
            # A video player hangs up whenever you jump elsewhere; a drive can
            # be unplugged mid-file. Either way the reply is already half sent.
            remaining = remaining or 1
        if remaining:
            # Short of what was promised: hang up, so the player notices now
            # instead of waiting for bytes that will never come.
            self.close_connection = True

    def _send(self, status: int, body: bytes, content_type: str,
              extra_headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # This page is served to one local browser and must never be embedded
        # or cached by anything else.
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        # Read and throw away any body the client is still sending. The browser
        # reuses one connection for many requests, so an unread body would be
        # parsed as the *next* request and fail with something baffling. This
        # is what turns "That file is too big" into a generic network error.
        self._drain_body()
        self._json(status, {"error": message})

    def _content_length(self) -> int:
        """The declared body size, or -1 if the header is missing or nonsense."""
        raw = self.headers.get("Content-Length")
        if raw is None:
            return 0
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return -1
        return value if value >= 0 else -1

    def _drain_body(self) -> None:
        """Swallow an unread request body so the connection stays usable."""
        if getattr(self, "_body_read", False):
            return
        self._body_read = True
        remaining = self._content_length()
        if remaining <= 0:
            return
        if remaining > MAX_UPLOAD_BYTES:
            # Too much to swallow politely; hang up instead of reading it all.
            self.close_connection = True
            return
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 64 * 1024))
            if not chunk:
                break
            remaining -= len(chunk)

    # -- keeping other websites out ---------------------------------------
    def _is_local_request(self) -> bool:
        """
        Decide whether this request really came from our own page.

        Any website you happen to have open can quietly send requests to
        http://127.0.0.1 in the background. It cannot normally *read* the reply,
        but it can make things happen — so requests that announce a foreign
        origin, or that reach us via a domain name rather than the loopback
        address, are refused outright. This is the whole of the app's security
        model, and it is the reason the server binds to 127.0.0.1 only.
        """
        host = (self.headers.get("Host") or "").split(":")[0].strip("[]")
        if host not in ("127.0.0.1", "localhost", "::1", ""):
            return False
        origin = self.headers.get("Origin")
        if origin:
            hostname = urlparse(origin).hostname
            if hostname not in ("127.0.0.1", "localhost", "::1"):
                return False
        return True

    # -- routing ----------------------------------------------------------
    def do_GET(self):
        if not self._is_local_request():
            return self._error(403, "This server only answers your own browser.")
        path = urlparse(self.path).path

        if path.startswith("/api/divein/"):          # Dive In
            return self.server.divein.handle(self, "GET", path)
        if path.startswith("/api/dig/"):             # The Dig's live preview
            return self.server.dig.handle(self, path)
        if path == "/":
            return self._serve_static("index.html")
        if path.startswith("/static/"):
            return self._serve_static(path[len("/static/"):])
        if path == "/api/health":
            cfg = self.server.make_config()
            return self._json(200, {
                "ok": True,
                # Changes when the app is restarted: the page's renders are gone then.
                "run": self.server.run_id,
                "version": self.server.version,
                "ffmpeg": shutil.which("ffmpeg") is not None,
                "ffprobe": shutil.which("ffprobe") is not None,
                # The brand font is licensed, so it is not in the public repo.
                # Without it captions render in a substitute, which is easy to
                # miss until a video is already posted. Say so up front.
                "brand_font": cfg.font_path is not None,
                "overlay": cfg.overlay_path is not None,
                "fallback_art": cfg.fallback_path is not None,
            })
        if path == "/api/jobs":
            return self._json(200, [self._job_payload(j)
                                    for j in self.server.jobs.list()])
        if path.startswith("/api/jobs/"):
            rest = path[len("/api/jobs/"):]
            if rest.endswith("/file"):
                return self._serve_job_file(rest[:-len("/file")])
            if rest.endswith("/zip"):
                return self._serve_batch_zip(rest[:-len("/zip")])
            if "/items/" in rest:
                job_id, _, index = rest.partition("/items/")
                return self._serve_batch_item(job_id, index)
            job = self.server.jobs.get(rest)
            if job is None:
                return self._error(404, "No such job.")
            return self._json(200, self._job_payload(job))
        return self._error(404, "Not found.")

    def do_POST(self):
        if not self._is_local_request():
            return self._error(403, "This server only answers your own browser.")
        path = urlparse(self.path).path
        if path.startswith("/api/divein/"):          # Dive In
            return self.server.divein.handle(self, "POST", path)
        if path == "/api/render":
            return self._start_render()
        if path == "/api/inspect":
            return self._inspect()
        if path == "/api/inspect-file":
            return self._inspect_file()
        if path == "/api/upload":
            return self._upload()
        if path == "/api/batch":
            return self._start_batch()
        if path == "/api/save":
            return self._save()
        if path == "/api/choose-save-folder":
            return self._choose_save_folder()
        return self._error(404, "Not found.")

    def _read_form(self):
        """Read and parse a multipart body, or send the error and return None."""
        length = self._content_length()
        if length < 0:
            self._error(400, "The request had a malformed length.")
            return None
        if length == 0:
            self._error(400, "The request had no body.")
            return None
        if length > MAX_UPLOAD_BYTES:
            self._error(413, f"That file is too big. The limit is "
                             f"{MAX_UPLOAD_BYTES // (1024 * 1024)}MB.")
            return None
        body = self.rfile.read(length)
        self._body_read = True
        try:
            return parse_multipart(body, self.headers.get("Content-Type", ""))
        except ParseError as exc:
            self._error(400, str(exc))
            return None

    def _inspect(self) -> None:
        form = self._read_form()
        if form is None:
            return
        _, files = form
        if "audio" not in files:
            return self._error(400, "No audio file was chosen.")
        service: RenderService = self.server.render_service
        path = service.save_upload(files["audio"].filename,
                                   files["audio"].content)
        fallback = self.server.make_config().fallback_path
        result = inspect_audio(
            path,
            has_override_artwork="artwork" in files,
            fallback_available=fallback is not None,
            fallback_path=fallback,
        )
        # Hand back the stored path so a following render can reuse the upload
        # instead of sending the same 10MB up the pipe a second time.
        result["upload_token"] = os.path.basename(path)
        return self._json(200, result)

    def _inspect_file(self) -> None:
        """
        The same as /api/inspect, for one track sent as the whole request body.

        Written to disk as it arrives rather than held in memory, so a long
        24-bit WAV (well over 100MB) is fine.
        """
        length = self._content_length()
        if length <= 0:
            return self._error(400, "No audio file was sent.")
        if length > MAX_FILE_BYTES:
            self._drain_body()
            return self._error(413, "That file is over 2GB.")
        service: RenderService = self.server.render_service
        name = unquote(self.headers.get("X-Filename", "")) or "track"
        _, extension = os.path.splitext(os.path.basename(name))
        extension = re.sub(r"[^A-Za-z0-9.]", "", extension)[:12]
        digest = hashlib.sha256()
        handle, partial = tempfile.mkstemp(dir=service.uploads_dir, suffix=".part")
        try:
            with os.fdopen(handle, "wb") as out:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    out.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            self._body_read = True
            if remaining:
                return self._error(400, "The upload was cut short.")
            # Named by its contents, as save_upload does: the same file twice is kept once.
            path = os.path.join(service.uploads_dir, digest.hexdigest()[:32] + extension)
            os.replace(partial, path)
        finally:
            if os.path.exists(partial):
                os.remove(partial)
        fallback = self.server.make_config().fallback_path
        result = inspect_audio(path, fallback_available=fallback is not None,
                               fallback_path=fallback)
        result["upload_token"] = os.path.basename(path)
        return self._json(200, result)

    # -- static files -----------------------------------------------------
    def _serve_static(self, relative: str) -> None:
        # `relative` comes from the URL, so it is untrusted. Resolve it and
        # confirm the result is genuinely inside the static folder before
        # opening anything.
        candidate = os.path.realpath(os.path.join(STATIC_DIR, unquote(relative)))
        if not candidate.startswith(os.path.realpath(STATIC_DIR) + os.sep):
            return self._error(403, "Forbidden.")
        if not os.path.isfile(candidate):
            return self._error(404, "Not found.")
        content_type, _ = mimetypes.guess_type(candidate)
        with open(candidate, "rb") as handle:
            self._send(200, handle.read(),
                       content_type or "application/octet-stream")

    # -- jobs -------------------------------------------------------------
    def _job_payload(self, job) -> dict:
        payload = job.as_dict()
        payload["probe"] = getattr(job, "probe", None) or None
        if job.kind == "batch":
            payload["items"] = self._batch_items_payload(job)
            payload["zip_url"] = (f"/api/jobs/{job.id}/zip"
                                  if job.status == "done" else None)
            return payload
        if job.status == "done":
            payload["download_url"] = f"/api/jobs/{job.id}/file"
            payload["filename"] = os.path.basename(job.result) if isinstance(job.result, str) else ""
        return payload

    def _serve_job_file(self, job_id: str) -> None:
        job = self.server.jobs.get(job_id)
        if job is None:
            return self._error(404, "No such job.")
        if job.status != "done" or not job.result:
            return self._error(409, "That video is not finished yet.")
        if not os.path.isfile(job.result):
            return self._error(404, "The finished file is no longer on disk.")
        self._send_file(job.result, "video/mp4", os.path.basename(job.result))

    def _upload(self) -> None:
        """Store one file and hand back a token for it."""
        form = self._read_form()
        if form is None:
            return
        _, files = form
        upload = files.get("file") or files.get("artwork") or files.get("audio")
        if upload is None:
            return self._error(400, "No file was sent.")
        if upload is files.get("artwork") and not is_image(upload.content):
            return self._error(400, "That image couldn't be opened. JPG or PNG works; "
                                    "iPhone HEIC photos need exporting as JPG first.")
        path = self.server.render_service.save_upload(upload.filename,
                                                      upload.content)
        return self._json(200, {"upload_token": os.path.basename(path)})

    def _resolve_token(self, token: str) -> str | None:
        """
        Turn an upload token back into a path, or None if it is not one of ours.

        The token comes from the browser, so it is untrusted: it is treated as a
        bare filename inside the uploads folder and the resolved path is checked
        to be genuinely inside it before anything is opened.
        """
        if not token or "/" in token or "\\" in token or token.startswith("."):
            return None
        uploads = os.path.realpath(self.server.render_service.uploads_dir)
        candidate = os.path.realpath(os.path.join(uploads, token))
        if not candidate.startswith(uploads + os.sep):
            return None
        return candidate if os.path.isfile(candidate) else None

    def _read_json(self):
        length = self._content_length()
        if length <= 0 or length > 4 * 1024 * 1024:
            self._error(400, "The request body was missing or too large.")
            return None
        body = self.rfile.read(length)
        self._body_read = True
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._error(400, "The request body was not valid JSON.")
            return None

    # -- saving straight into a folder ------------------------------------
    def _choose_save_folder(self) -> None:
        payload = self._read_json()
        if payload is None:
            return
        from app.divein import folders
        try:
            folder = folders.choose_folder(str(payload.get("start") or "") or None,
                                           prompt="Choose where to save the videos")
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return self._error(500, str(exc))
        return self._json(200, {"folder": folder})

    def _finished_file(self, entry) -> tuple[str, str] | None:
        """(where a finished video is, what to call it), or None if it's gone."""
        if not isinstance(entry, dict) or not isinstance(entry.get("index"), int):
            return None
        job_id, index = str(entry.get("job")), entry["index"]
        job = self.server.jobs.get(job_id)
        if job is None or index < 0:
            return None
        if job.kind == "batch":
            results = getattr(job, "results", None) or []
            if index >= len(results) or results[index].status != "done":
                return None
            result = results[index]
            path, name = result.output_path, os.path.basename(result.output_path)
            if isinstance(entry.get("n"), int) and 1 <= entry["n"] <= 999:
                name = gv.output_filename(result.item.artist, result.item.track, entry["n"])
        else:
            files = self.server.divein._files.get(job_id) or []
            if index >= len(files) or job.status not in ("done", "error"):
                return None
            path, name = files[index], os.path.basename(files[index])
        return (path, name) if os.path.isfile(path) else None

    def _save(self) -> None:
        """Copy finished videos into a folder. Never replaces a file unless told to."""
        payload = self._read_json()
        if payload is None:
            return
        wanted = payload.get("files")
        found = [self._finished_file(e) for e in wanted] if isinstance(wanted, list) else []
        if not found or None in found:
            return self._error(404, "Those videos are gone: the app was restarted since "
                                    "they were made. Make them again.")
        try:
            saved = save_files(payload.get("folder"), found, replace=payload.get("replace") is True)
        except FilesExist as exc:
            return self._json(409, {"error": str(exc), "exists": exc.names})
        except SaveError as exc:
            return self._error(400, str(exc))
        return self._json(200, {"saved": saved})

    def _start_batch(self) -> None:
        payload = self._read_json()
        if payload is None:
            return
        raw_items = payload.get("items") or []
        if not raw_items:
            return self._error(400, "There are no tracks in this batch.")

        # Resolve every token BEFORE starting anything. A batch takes minutes;
        # finding out at track seven that its file was never uploaded is much
        # worse than refusing the whole thing up front.
        cfg = self.server.make_config(preview=bool(payload.get("preview")),
                                      level=bool(payload.get("level")))
        items = []
        for position, entry in enumerate(raw_items, start=1):
            # Its place in the list, which isn't its place here if others were left out.
            if isinstance(entry.get("position"), int) and 1 <= entry["position"] <= 999:
                position = entry["position"]
            audio_path = self._resolve_token(entry.get("upload_token", ""))
            if audio_path is None:
                return self._error(
                    400, f"Track {position} refers to a file the app does not "
                         f"have. Choose it again.")
            artwork_path = None
            if entry.get("artwork") == "dfi":        # the default, even over a cover
                artwork_path = cfg.fallback_path
                if artwork_path is None:
                    return self._error(400, "The DFI artwork is missing from the app's "
                                            "assets folder.")
            elif entry.get("artwork_token"):
                artwork_path = self._resolve_token(entry["artwork_token"])
                if artwork_path is None:
                    return self._error(
                        400, f"The replacement artwork for track {position} is "
                             f"missing. Choose it again.")
            items.append(BatchItem(
                audio_path=audio_path, artwork_path=artwork_path,
                clip_start=(entry.get("clip_start") or "0:00").strip() or "0:00",
                track=(entry.get("track") or "").strip() or "Untitled",
                artist=(entry.get("artist") or "").strip(),
                position=position,
            ))

        service = self.server.render_service

        # The job holds the results list from the start and render_batch
        # appends to it, so the page can show each video as it lands instead
        # of everything appearing at the end.
        live_results: list = []

        def work(progress):
            return render_batch(service, items, cfg,
                                progress=lambda f, m="": progress(f, m),
                                results=live_results)

        job = self.server.jobs.submit(
            "batch", work, label=f"Batch of {len(items)}")
        job.results = live_results
        self._json(202, self._job_payload(job))

    def _batch_items_payload(self, job) -> list:
        payload = []
        for index, result in enumerate(getattr(job, "results", []) or []):
            entry = {
                "position": result.position,
                "track": result.item.track,
                "artist": result.item.artist,
                "status": result.status,
                "running": result.started and result.status == "pending",
                "filename": result.filename,
                "error": result.error,
                "probe": result.probe or None,
            }
            if result.status == "done":
                entry["download_url"] = f"/api/jobs/{job.id}/items/{index}"
            payload.append(entry)
        return payload

    def _serve_batch_item(self, job_id: str, index: str) -> None:
        job = self.server.jobs.get(job_id)
        if job is None:
            return self._error(404, "No such job.")
        results = getattr(job, "results", []) or []
        try:
            result = results[int(index)]
        except (ValueError, IndexError):
            return self._error(404, "No such track in that batch.")
        if result.status != "done" or not result.output_path:
            return self._error(409, "That track has not finished.")
        self._send_file(result.output_path, "video/mp4", self._numbered(result))

    def _numbered(self, result) -> str:
        """The video's name, with the number its place in the list has now (?n=3)."""
        n = parse_qs(urlparse(self.path).query).get("n", [""])[0]
        if not n.isdigit() or not 1 <= int(n) <= 999:
            return os.path.basename(result.output_path)
        return gv.output_filename(result.item.artist, result.item.track, int(n))

    def _serve_batch_zip(self, job_id: str) -> None:
        job = self.server.jobs.get(job_id)
        if job is None:
            return self._error(404, "No such job.")
        if job.status not in ("done", "error"):
            return self._error(409, "That batch is still running.")
        results = getattr(job, "results", []) or []
        blob = zip_results(results)
        if not blob or len(results) == 0:
            return self._error(409, "There is nothing finished to download.")
        self._send(200, blob, "application/zip",
                   {"Content-Disposition": 'attachment; filename="dfi-videos.zip"'})

    def _start_render(self) -> None:
        form = self._read_form()
        if form is None:
            return
        fields, files = form

        if "audio" not in files:
            return self._error(400, "No audio file was chosen.")

        service: RenderService = self.server.render_service
        audio_path = service.save_upload(files["audio"].filename,
                                         files["audio"].content)
        artwork_path = None
        if "artwork" in files:
            artwork_path = service.save_upload(files["artwork"].filename,
                                               files["artwork"].content)

        track = fields.get("track", "").strip() or "Untitled"
        artist = fields.get("artist", "").strip() or "Unknown artist"
        cfg = self.server.make_config(preview=fields.get("preview") == "1")

        request = RenderRequest(
            audio_path=audio_path, artwork_path=artwork_path,
            clip_start=fields.get("clip_start", "0:00").strip() or "0:00",
            track=track, artist=artist, cfg=cfg,
        )

        # `probe` is a plain box the work fills in. It cannot refer to the Job
        # itself: submit() starts the thread BEFORE it returns, so a render
        # that finished quickly would reach for a variable that did not exist
        # yet. That was hidden only by renders taking a few seconds.
        probe_box: dict = {}

        def work(progress):
            path = service.render(request, progress=progress)
            # Probe every render: the difference between "it did not crash"
            # and "the file really is what we promised".
            probe_box.update(service.probe(path))
            return path

        job = self.server.jobs.submit("render", work, label=f"{artist} — {track}")
        job.probe = probe_box
        self._json(202, self._job_payload(job))


class DFIServer(ThreadingHTTPServer):
    """The server, plus the shared things every request needs."""
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, work_dir=None, verbose=False,
                 config_overrides=None):
        super().__init__(address, handler)
        self.run_id = os.urandom(4).hex()
        self.version = app_version()
        self.jobs = JobStore()
        from app.divein.api import DiveInService, tidy_uploads      # Dive In
        from app.dig import DigService
        # A real run's scratch folder is wiped on every start, so the camera
        # sound it took minutes to read is kept in the Mac's own caches instead.
        # So are uploaded tracks, mixes and photos, so a reload (or a restart)
        # picks up where you were.
        caches = os.path.expanduser("~/Library/Caches/DFI Video Maker")
        owned = work_dir is None
        tracks = os.path.join(caches, "dig-uploads") if owned else None
        self.render_service = RenderService(work_dir=work_dir, uploads_dir=tracks)
        if tracks:
            tidy_uploads(tracks, KEEP_TRACKS_BYTES)
        self.dig = DigService(self)
        self.divein = DiveInService(self.render_service.work_dir, self.jobs,
                                    os.path.join(caches, "footage-audio") if owned else None,
                                    os.path.join(caches, "divein-uploads") if owned else None)
        self.verbose = verbose
        self.config_overrides = config_overrides or {}

    def handle_error(self, request, client_address):
        """
        A browser closing a connection mid-request is normal, not an error.

        Left alone, every abandoned request prints a traceback, which buries
        the ones that actually matter.
        """
        import sys
        kind = sys.exc_info()[0]
        if kind is not None and issubclass(kind, (ConnectionError, BrokenPipeError,
                                                  TimeoutError)):
            return
        super().handle_error(request, client_address)

    def make_config(self, preview: bool = False, level: bool = False) -> gv.RenderConfig:
        """
        Build the render settings.

        `preview` renders a smaller, quicker version for checking the framing;
        everything else about it — the shape, the spin, the blur — is identical,
        so what you see is what you get.
        """
        settings = dict(
            overlay_path=self._asset("overlay-portrait.png"),
            fallback_path=self._asset("fallback.png"),
            font_path=self._asset(os.path.join("fonts", "SquidBoyV4-Regular.otf")),
            motion_blur_samples=10,
            shutter_fraction=0.7,
        )
        settings.update(self.config_overrides)
        if level:
            settings["loudness_target"] = LOUDNESS
        if preview:
            settings.update(canvas_w=432, canvas_h=540, circle_diameter=332,
                            hole_diameter=10, clip_length_seconds=3)
        return gv.RenderConfig(**{k: v for k, v in settings.items()
                                  if v is not None})

    @staticmethod
    def _asset(relative: str) -> str | None:
        path = os.path.join(REPO_DIR, "assets", relative)
        return path if os.path.exists(path) else None


def create_server(host: str = "127.0.0.1", port: int = 8790,
                  work_dir: str | None = None, verbose: bool = False,
                  config_overrides: dict | None = None) -> DFIServer:
    """
    Build the server, bound to the loopback address only.

    Binding to 127.0.0.1 rather than 0.0.0.0 means nothing else on the wifi —
    a cafe, a shared office — can reach it. It is only ever your own machine.
    """
    return DFIServer((host, port), _Handler, work_dir=work_dir,
                     verbose=verbose, config_overrides=config_overrides)
