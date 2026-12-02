"""
Dive In's part of the local server.

Everything lives under /api/divein/. The existing app hands those requests
over and otherwise doesn't know this exists.

Uploads here stream straight to disk rather than being held in memory, because
a whole mix can be several hundred megabytes — far past the limit the rest of
the app sets for single tracks.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import traceback
import unicodedata
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, quote, unquote, urlparse

import numpy as np

import generate_video as gv
from app.divein.audio import analyse, decode_excerpt
from app.divein.compose import Scene, font_path, load_photo, missing_glyphs
from app.divein.config import DEFAULTS, ConfigError, for_aspect, merge_config
from app.divein.footage import FootageError, _probe, find_mix, list_videos, tidy_cache
from app.divein.render import render_still, render_video, write_wav
from app.divein import folders, footage_clip, soundcloud, transitions
from app.divein.footage_look import OPTIONS as LOOK_OPTIONS, FootageLook, Graphics

MAX_UPLOAD_BYTES = 3 * 1024 * 1024 * 1024        # 3GB: any mix, any format
CHUNK = 1024 * 1024
UPLOADS_BYTES = 6 * 1024 ** 3                    # mixes and photos kept: a dozen or so mixes
LONG_CLIP = 600.0          # seconds: a clip longer than this has its beats found...
LONG_CLIP_RATE = 11025     # ...from its sound at this rate, so an hour-long one fits in memory


def tidy_uploads(folder: str, max_bytes: int = UPLOADS_BYTES) -> None:
    """
    Clear half-finished uploads, then drop the longest-unused files until the
    folder is within `max_bytes`. Uploads are kept between runs so a reload
    (or a restart of the app) can pick up where you left off.
    """
    if not os.path.isdir(folder):
        return
    kept = []
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        try:
            if not os.path.isfile(path):
                continue
            modified = os.path.getmtime(path)
            if name.endswith(".part"):
                # Only stale ones: another copy of the app may be uploading now.
                if time.time() - modified > 86400:
                    os.remove(path)
            else:
                kept.append((modified, os.path.getsize(path), path))
        except FileNotFoundError:
            continue                                 # gone meanwhile: fine
    total = sum(size for _, size, _ in kept)
    for _, size, path in sorted(kept):
        if total <= max_bytes:
            break
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        total -= size


DROPPED_DAYS = 30                                # dropped videos kept this long since last used


def tidy_dropped(folder: str, days: float = DROPPED_DAYS) -> None:
    """Remove drops (folders of dropped videos) nobody has used for `days`."""
    if not os.path.isdir(folder):
        return
    for entry in os.scandir(folder):
        try:
            if entry.is_dir() and time.time() - entry.stat().st_mtime > days * 86400:
                shutil.rmtree(entry.path, ignore_errors=True)
        except OSError:
            continue


class BadRequest(ValueError):
    """Something in the request a person needs to fix. Becomes a 400."""


class _LRU(OrderedDict):
    """
    A small cache that keeps the most recent few things.

    If two requests want the same thing at once, the second waits for the
    first rather than building it again — so a burst of preview requests
    can't pile up duplicate copies in memory.
    """
    def __init__(self, size):
        super().__init__()
        self.size = size
        self.lock = threading.Lock()
        self._building: dict = {}

    def get_or(self, key, make):
        while True:
            with self.lock:
                if key in self:
                    self.move_to_end(key)
                    return self[key]
                waiting = self._building.get(key)
                if waiting is None:
                    done = threading.Event()
                    self._building[key] = done
                    break
            waiting.wait()
        try:
            value = make()
            with self.lock:
                self[key] = value
                while len(self) > self.size:
                    self.popitem(last=False)
            return value
        finally:
            with self.lock:
                self._building.pop(key, None)
            done.set()


def frame_at(time: float, fps: int, seconds: float) -> int:
    """The frame shown at `time` seconds into the clip (nearest, not floored)."""
    last = max(0, int(round(seconds * fps)) - 1)
    return int(min(last, max(0, round(float(time) * fps))))


def _scrub_paths(message: str) -> str:
    """Keep private file paths out of anything shown on the page."""
    return re.sub(r"(/[^\s:'\"]+)+", "…", message)


class DiveInService:
    def __init__(self, work_dir: str, jobs, footage_cache: str | None = None,
                 uploads: str | None = None):
        self.root = os.path.join(work_dir, "divein")
        self.uploads = uploads or os.path.join(self.root, "uploads")
        self.outputs = os.path.join(self.root, "output")
        os.makedirs(self.uploads, exist_ok=True)
        os.makedirs(self.outputs, exist_ok=True)
        tidy_uploads(self.uploads)
        self.dropped = os.path.join(self.uploads, "dropped")
        tidy_dropped(self.dropped)
        self.jobs = jobs
        self._photos = _LRU(4)
        self._scenes = _LRU(2)
        self._layer_cache = _LRU(8)
        self._overviews = _LRU(8)
        self._transitions = _LRU(8)
        self._audio = _LRU(6)
        self._files: dict[str, list] = {}
        self._footage_jobs: set[str] = set()
        # mix token -> (its videos, where it was found in them), kept together so
        # the one can never be paired with another search's other.
        self._footage: dict[str, tuple[list[str], list[dict]]] = {}
        self._sync: dict[str, list[dict]] = {}           # export job -> each clip's measured sync
        self.footage_cache = footage_cache or os.path.join(self.root, "footage-audio")
        self._footage_latest: dict[str, object] = {}     # mix token -> newest search
        # Clips read from a folder, with no mix: token -> (their paths, what was found out).
        self._clips: dict[str, tuple[list[str], list[dict]]] = {}
        self._clip_jobs: set[str] = set()
        self._mix_jobs: set[str] = set()                # mixes being fetched from SoundCloud
        self._clip_exports: set[str] = set()            # their files zip up as "Clips.zip"
        self._thumbs = _LRU(200)
        # DJI's D-Log M to Rec.709 file. Kept off GitHub (the repo is public and
        # the file is DJI's), so each Mac has its own copy.
        repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.lut_path = os.path.join(repo, "assets", "luts", "dji-dlogm-to-rec709.cube")
        tidy_cache(self.footage_cache)
        self._durations: dict[str, float] = {}
        self._still_lock = threading.Lock()
        self._zip_lock = threading.Lock()
        self._latest_still: OrderedDict = OrderedDict()   # page -> newest request
        self._whole_lock = threading.Lock()
        self._whole_making: set[str] = set()              # mixes being decoded whole

    # ── routing ──────────────────────────────────────────────────────────
    def handle(self, h, method: str, path: str) -> None:
        """Answer one /api/divein/ request on handler `h`. Always answers."""
        try:
            if method == "GET" and path == "/api/divein/defaults":
                return h._json(200, self.defaults())
            if method == "GET" and path == "/api/divein/overview":
                query = parse_qs(urlparse(h.path).query)
                return h._json(200, self._overview(query.get("audio", [""])[0],
                                                   query.get("per_second", [None])[0]))
            if method == "GET" and path == "/api/divein/photo":
                token = parse_qs(urlparse(h.path).query).get("token", [""])[0]
                photo = self._resolve(token, "photo")
                kinds = {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}
                kind = kinds.get(os.path.splitext(photo)[1].lower(), "image/jpeg")
                return h._send_file(photo, kind, "photo")
            if method == "GET" and path == "/api/divein/excerpt":
                return self._excerpt(h)
            if method == "GET" and path == "/api/divein/lut":
                if not os.path.isfile(self.lut_path):
                    return h._error(404, "DJI's D-Log M colour file isn't installed: put it in "
                                         "assets/luts/dji-dlogm-to-rec709.cube.")
                return h._send_file(self.lut_path, "text/plain; charset=utf-8", "lut.cube")
            if method == "GET" and path == "/api/divein/transitions":
                token = parse_qs(urlparse(h.path).query).get("audio", [""])[0]
                return h._json(200, self._find_transitions(token))
            if method == "GET" and path == "/api/divein/clips/thumb":
                return self._clip_thumb(h)
            if method == "GET" and path == "/api/divein/footage/video":
                return self._footage_video(h)
            if method == "GET" and path.startswith("/api/divein/jobs/"):
                return self._job_route(h, path[len("/api/divein/jobs/"):])
            if method == "POST" and path == "/api/divein/upload":
                return h._json(200, self.upload(h))
            if method == "POST" and path == "/api/divein/soundcloud":
                return h._json(202, self._job_payload(self._from_soundcloud(self._read_json(h))))
            if method == "POST" and path == "/api/divein/still":
                result = self._still(self._read_json(h))
                if result is None:                      # a newer one superseded it
                    return h._send(204, b"", "image/jpeg")
                body, warning = result
                extra = {"X-Divein-Warning": quote(warning)} if warning else None
                return h._send(200, body, "image/jpeg", extra)
            if method == "POST" and path == "/api/divein/layers":
                return h._send(200, self._layers(self._read_json(h)), "image/png")
            if method == "POST" and path in ("/api/divein/preview", "/api/divein/export"):
                payload = self._read_json(h)
                job = self._start(payload, preview=path.endswith("preview"))
                return h._json(202, self._job_payload(job))
            if method == "POST" and path == "/api/divein/dropped":
                return h._json(200, {"folder": self._dropped(self._read_json(h))})
            if method == "POST" and path == "/api/divein/cover":
                return h._json(202, self._job_payload(self._cover(self._read_json(h))))
            if method == "POST" and path == "/api/divein/choose-folder":
                start = str(self._read_json(h).get("start") or "") or None
                return h._json(200, {"folder": folders.choose_folder(start)})
            if method == "POST" and path == "/api/divein/locate-folder":
                return self._locate_folder(h)
            if method == "POST" and path == "/api/divein/clips":
                return h._json(202, self._job_payload(self._read_clips(self._read_json(h))))
            if method == "POST" and path == "/api/divein/footage":
                return h._json(202, self._job_payload(self._find_footage(self._read_json(h))))
            return h._error(404, "Not found.")
        except (BadRequest, ConfigError, FootageError, soundcloud.LinkError) as exc:
            return h._error(400, str(exc))
        except Exception as exc:                       # noqa: BLE001
            # Never leave the page with a dropped connection: say something.
            traceback.print_exc()
            return h._error(500, "Something went wrong drawing that: "
                                 + _scrub_paths(str(exc) or exc.__class__.__name__))

    def defaults(self) -> dict:
        fonts = {name: font_path(name) is not None
                 for name in {DEFAULTS["tape"]["font"], DEFAULTS["name"]["font"]}}
        return {"defaults": DEFAULTS, "fonts": fonts}

    # ── uploads ──────────────────────────────────────────────────────────
    def upload(self, h) -> dict:
        kind = parse_qs(urlparse(h.path).query).get("kind", [""])[0]
        if kind not in ("photo", "audio", "video"):
            h._drain_body()
            raise BadRequest("Upload kind must be photo, audio or video.")
        length = h._content_length()
        if length <= 0:
            raise BadRequest("The upload was empty.")
        if length > MAX_UPLOAD_BYTES:
            raise BadRequest("That file is over 3GB.")

        # The page percent-encodes the name: browsers refuse to send anything
        # beyond Latin-1 in a header, and names like "Dom’s mix" are common.
        name = unquote(h.headers.get("X-Filename", "")) or "upload"
        _, ext = os.path.splitext(os.path.basename(name))
        ext = re.sub(r"[^A-Za-z0-9.]", "", ext)[:12]
        digest = hashlib.sha256()
        handle, tmp = tempfile.mkstemp(dir=self.uploads, suffix=".part")
        try:
            with os.fdopen(handle, "wb") as out:
                remaining = length
                while remaining > 0:
                    chunk = h.rfile.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    out.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            h._body_read = True
            if remaining:
                raise BadRequest("The upload was cut short.")
            token = digest.hexdigest()[:32] + ext
            final = os.path.join(self.uploads, token)
            # Checked before it's kept: a refused file mustn't linger on disk.
            info = {"token": token, "kind": kind, "name": os.path.basename(name)}
            if kind == "photo":
                try:
                    photo = load_photo(tmp)
                except Exception:                  # noqa: BLE001
                    raise BadRequest("That photo couldn't be opened. JPG or PNG works; "
                                     "iPhone HEIC photos need exporting as JPG first.")
                info.update(width=photo.width, height=photo.height)
            elif kind == "audio":
                info["duration"] = self._duration(tmp)
            os.replace(tmp, final)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        if kind == "audio":
            self._durations[token] = info["duration"]
            self.whole_sound(final)                      # ready by the time Play is pressed
        return info

    def _duration(self, path: str) -> float:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path], capture_output=True, text=True)
        try:
            value = float(result.stdout.strip())
        except ValueError:
            value = 0.0
        if result.returncode != 0 or value <= 0:
            raise BadRequest("That audio file couldn't be read. MP3, WAV, FLAC, "
                             "M4A and AIFF all work.")
        return value

    def _resolve(self, token, what: str) -> str:
        if not isinstance(token, str) or not token or "/" in token or "\\" in token \
                or token.startswith("."):
            raise BadRequest(f"The {what} needs choosing again.")
        root = os.path.realpath(self.uploads)
        path = os.path.realpath(os.path.join(root, token))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            raise BadRequest(f"The {what} needs choosing again.")
        try:
            os.utime(path)                               # in use: kept longest when tidying
        except OSError:
            pass
        return path

    def _photo(self, token):
        path = self._resolve(token, "photo")             # also marks it as in use
        return self._photos.get_or(token, lambda: load_photo(path))

    # ── building a design from a request ─────────────────────────────────
    def _read_json(self, h) -> dict:
        length = h._content_length()
        if length <= 0 or length > 4 * 1024 * 1024:
            raise BadRequest("The request was empty or too large.")
        body = h.rfile.read(length)
        h._body_read = True
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise BadRequest("The request wasn't valid JSON.")
        if not isinstance(data, dict):
            raise BadRequest("The request wasn't a JSON object.")
        return data

    # Settings that belong to controls on the page. If the Tuning box set them
    # too, one would silently win — so say where to change them instead.
    PAGE_CONTROLS = {("glyph", "mode"): "the Style buttons",
                     ("twitch", "enabled"): "the Kick twitch checkbox",
                     ("audio", "clip_seconds"): "the Clip length box",
                     ("audio", "drive"): "the Motion buttons",
                     ("logo", "enabled"): "the Logo switch",
                     ("tape", "enabled"): "the Tape switch",
                     ("name", "enabled"): "the Name switch",
                     ("canvas", "width"): "the 4:5 and 9:16 buttons",
                     ("canvas", "height"): "the 4:5 and 9:16 buttons"}

    def _config(self, d: dict, square: bool = False) -> dict:
        """The settings for this design: the 4:5 or 9:16 video's, or (`square`) the 1:1 JPG's."""
        overrides = d.get("overrides") or {}
        if not isinstance(overrides, dict):
            raise BadRequest("The Tuning box must contain a JSON object, like {}.")
        for (group, key), control in self.PAGE_CONTROLS.items():
            if isinstance(overrides.get(group), dict) and key in overrides[group]:
                raise BadRequest(f"{group}.{key} is set with {control} on the page, "
                                 f"not in Tuning. (Style, twitch, clip length and shape live there.)")
        if "accent" in overrides:
            raise BadRequest("accent is set with the Colour buttons on the page, not in Tuning.")
        cfg = merge_config(overrides)
        colour = d.get("colour", cfg["accent"])
        if colour not in cfg["accents"]:
            raise BadRequest(f"Colour must be one of: {', '.join(cfg['accents'])}.")
        cfg["accent"] = colour
        mode = d.get("glyph", cfg["glyph"]["mode"])
        if mode not in ("rings", "none"):
            raise BadRequest("The coil is either rings or none.")
        cfg["glyph"]["mode"] = mode
        cfg["twitch"]["enabled"] = bool(d.get("twitch", cfg["twitch"]["enabled"]))
        graphics = d.get("graphics") if isinstance(d.get("graphics"), dict) else {}
        for piece in ("logo", "tape", "name"):
            cfg[piece]["enabled"] = bool(graphics.get(piece, True))
        motion = d.get("motion", cfg["audio"]["drive"])
        if motion not in ("kicks", "level"):
            raise BadRequest("Motion must follow kicks or level.")
        cfg["audio"]["drive"] = motion
        if d.get("clip_seconds") is not None:
            seconds = self._number(d["clip_seconds"], "Clip length")
            if not 0.5 <= seconds <= 120:
                raise BadRequest("Clip length must be between 0.5 and 120 seconds.")
            cfg["audio"]["clip_seconds"] = seconds
        if square:
            return cfg
        try:
            return for_aspect(cfg, str(d.get("aspect") or "4:5"))
        except ValueError as exc:
            raise BadRequest(str(exc))

    @staticmethod
    def _number(value, what: str) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise BadRequest(f"{what} must be a number.")
        if not math.isfinite(number):
            raise BadRequest(f"{what} must be a real number.")
        return number

    def _crop(self, d: dict) -> dict:
        crop = d.get("crop") or {}
        if not isinstance(crop, dict):
            raise BadRequest("The crop wasn't understood. Try Reset under the photo.")
        out = {"zoom": self._number(crop.get("zoom", 1.0), "Zoom"),
               "cx": self._number(crop.get("cx", 0.5), "The crop position"),
               "cy": self._number(crop.get("cy", 0.5), "The crop position")}
        out["zoom"] = min(max(out["zoom"], 1.0), 10.0)
        out["cx"] = min(max(out["cx"], 0.0), 1.0)
        out["cy"] = min(max(out["cy"], 0.0), 1.0)
        return out

    def _scene(self, d: dict, cfg: dict, fmt: str) -> Scene:
        photo_token = d.get("photo")
        crop = self._crop(d)
        artist = str(d.get("artist", ""))
        episode = str(d.get("episode", "")).strip() or "00.00"
        key = json.dumps([photo_token, crop, artist, episode, fmt, cfg], sort_keys=True)
        photo = self._photo(photo_token)
        return self._scenes.get_or(key, lambda: Scene(cfg, photo, artist, episode,
                                                      crop=crop, fmt=fmt))

    def _starts(self, d: dict) -> list[float]:
        raw = d.get("starts", "")
        parts = raw if isinstance(raw, list) else re.split(r"[,\n;]+", str(raw))
        parts = [str(p).strip() for p in parts if str(p).strip()]
        if not parts:
            raise BadRequest("Add at least one clip start time, like 45:10.")
        length = self._audio_length(d.get("audio")) if d.get("audio") else None
        out = []
        for p in parts:
            try:
                # A leading minus is refused outright: "-0:05" would otherwise
                # read as 5 seconds, because "-0" times 60 is still 0.
                seconds = float("nan") if p.startswith("-") else gv.parse_timecode(p)
            except gv.RenderError:
                seconds = float("nan")
            if not math.isfinite(seconds) or seconds < 0:
                raise BadRequest(f"Couldn't read the start time {p!r}. Use mm:ss or h:mm:ss.")
            if length is not None and seconds >= length:
                raise BadRequest(f"The start time {p} is after the end of the mix "
                                 f"(it's {self._clock(length)} long).")
            out.append(seconds)
        return out

    @staticmethod
    def _clock(seconds: float) -> str:
        s = int(seconds)
        return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 \
            else f"{s // 60}:{s % 60:02d}"

    def _audio_length(self, token) -> float:
        path = self._resolve(token, "audio file")
        if token not in self._durations:
            self._durations[token] = self._duration(path)
        return self._durations[token]

    def _analysis(self, d: dict, cfg: dict, start: float, seconds: float):
        audio = self._resolve(d.get("audio"), "audio file")
        episode = str(d.get("episode", "")).strip() or "00.00"
        sr = cfg["audio"]["sample_rate"]
        key = json.dumps([audio, start, seconds, episode, cfg["audio"], cfg["twitch"],
                          cfg["canvas"]["fps"]],
                         sort_keys=True)
        def make():
            samples = decode_excerpt(audio, start, seconds, sr)
            return samples, analyse(samples, sr, cfg["canvas"]["fps"], cfg, episode)
        return self._audio.get_or(key, make)

    # ── the live still ───────────────────────────────────────────────────
    def _still(self, d: dict):
        """
        The live preview picture: (jpeg bytes, warning) — or None if a newer
        request arrived first. While dragging, only the newest picture matters,
        so older requests are dropped rather than drawn, and only one is drawn
        at a time.
        """
        seq = d.get("seq")
        seq = int(self._number(seq, "seq")) if seq is not None else None
        # Counted per open page: a reloaded page starts again from 1, and must
        # not be mistaken for an old request from the page it replaced.
        client = str(d.get("client", ""))[:64]
        latest = self._latest_still
        if seq is not None:
            with self._still_lock:
                if seq < latest.get(client, -1):
                    return None
                latest[client] = seq
                latest.move_to_end(client)
                while len(latest) > 50:
                    latest.popitem(last=False)
        with self._still_lock:
            if seq is not None and seq < latest.get(client, -1):
                return None
            return self._draw_still(d)

    def _draw_still(self, d: dict):
        fmt = "square" if d.get("format") == "square" else "portrait"
        cfg = self._config(d, square=fmt == "square")
        scene = self._scene(d, cfg, fmt)
        analysis, frame = None, 0
        if d.get("audio") and d.get("time") is not None and fmt == "portrait":
            time = self._number(d["time"], "The preview time")
            start = self._preview_start(d, self._starts(d))
            seconds = cfg["audio"]["clip_seconds"]
            try:
                _, analysis = self._analysis(d, cfg, start, seconds)
            except ValueError as exc:
                raise BadRequest(str(exc))
            frame = frame_at(time, cfg["canvas"]["fps"], seconds)
        img = scene.frame(frame, analysis)
        buffer = io.BytesIO()
        img.save(buffer, "JPEG", quality=88)
        lacking = missing_glyphs(str(d.get("artist", "")) + str(d.get("episode", "")), cfg)
        warning = ("Squid Boy has no letter for: " + " ".join(lacking)
                   + ": it won't appear.") if lacking else ""
        return buffer.getvalue(), warning

    def _layers(self, d: dict) -> bytes:
        """Everything above the photo, for the page's quick drag draft."""
        fmt = "square" if d.get("format") == "square" else "portrait"
        cfg = self._config(d, square=fmt == "square")
        artist = str(d.get("artist", ""))
        episode = str(d.get("episode", "")).strip() or "00.00"
        footage = bool(d.get("footage"))                # footage has its own Dark edges switch
        key = json.dumps(["layers", artist, episode, fmt, footage, cfg], sort_keys=True)
        def make():
            buffer = io.BytesIO()
            Scene(cfg, None, artist, episode, fmt=fmt).layers(vignette=not footage).save(buffer, "PNG")
            return buffer.getvalue()
        return self._layer_cache.get_or(key, make)

    # ── the mix overview (for the timeline) ──────────────────────────────
    OVERVIEW_POINTS = 1200

    DETAIL_MAX = 20                 # points a second, for the close-up
    DETAIL_POINTS_MAX = 200_000

    def _overview(self, token, per_second=None) -> dict:
        """
        How loud the whole mix is, as ~1200 points from 0 to 1, for the
        timeline you click on to place clips. Decoded at low quality (1,000
        samples a second) since only the shape matters: a 2-hour mix takes
        a few seconds.

        With `per_second`, that many points for every second instead (1-20),
        for the close-up that shows a few minutes across the whole screen.
        """
        path = self._resolve(token, "audio file")
        self.whole_sound(path)                           # a restored mix: get it ready for playing
        points = self.OVERVIEW_POINTS
        if per_second is not None:
            try:
                rate = float(per_second)
            except ValueError:
                rate = 1.0
            rate = min(self.DETAIL_MAX, max(1.0, rate if math.isfinite(rate) else 1.0))
            points = min(self.DETAIL_POINTS_MAX,
                         max(1, int(round(self._audio_length(token) * rate))))

        def make():
            result = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", "1000",
                 "-f", "s16le", "pipe:1"], capture_output=True)
            if result.returncode != 0:
                raise BadRequest("That audio file couldn't be read.")
            x = np.frombuffer(result.stdout, dtype=np.int16).astype(np.float32) / 32768.0
            duration = self._audio_length(token)
            n = points
            if x.size < n:
                x = np.pad(x, (0, n - x.size))
            edges = np.linspace(0, x.size, n + 1).astype(int)
            rms = np.sqrt(np.add.reduceat(x * x, edges[:-1]) / np.maximum(np.diff(edges), 1))
            top = float(np.percentile(rms, 98)) or 1.0
            peaks = np.clip(rms / top, 0, 1)
            return {"duration": duration, "peaks": [round(float(v), 3) for v in peaks]}
        return self._overviews.get_or((path, points), make)

    def _excerpt(self, h):
        """
        One clip's stretch of the mix, as a WAV, for the page's Listen button.

        Cut here rather than by the browser jumping into the whole file:
        Safari can take ages to seek deep into a two-hour MP3, and browsers
        only find MP3 positions roughly, which would put footage out of step.
        Sent as a file because Safari won't play sound from a server that
        can't hand it pieces (ranges).
        """
        query = parse_qs(urlparse(h.path).query)
        token = query.get("audio", [""])[0]
        path = self._resolve(token, "audio file")
        start = self._number(query.get("start", [""])[0] or "x", "The start")
        seconds = self._number(query.get("seconds", [""])[0] or "x", "The length")
        if start < 0 or start >= self._audio_length(token):
            raise BadRequest("That start is outside the mix.")
        if not 0.5 <= seconds <= 120:
            raise BadRequest("A clip is 0.5 to 120 seconds long.")
        folder = os.path.join(self.root, "excerpts")
        os.makedirs(folder, exist_ok=True)
        name = hashlib.sha1(f"{path}|{start:.3f}|{seconds:.3f}".encode()).hexdigest()[:20] + ".wav"
        out = os.path.join(folder, name)
        if not os.path.exists(out):
            partial = f"{out}.{threading.get_ident()}.part"
            whole = self.whole_sound(path)
            if whole:                                    # a quick cut from the decoded mix
                self._cut_whole(whole, start, seconds, partial)
            else:                                        # the first few: decode just this stretch
                try:
                    samples = decode_excerpt(path, start, seconds, 44100)
                except ValueError as exc:
                    raise BadRequest(str(exc))
                write_wav(samples, 44100, partial)
            os.replace(partial, out)
            kept = sorted((os.path.getmtime(os.path.join(folder, n)), n)
                          for n in os.listdir(folder) if n.endswith(".wav"))
            for _, old in kept[:-30]:                    # the last 30 cuts are plenty
                os.remove(os.path.join(folder, old))
        return h._send_file(out, "audio/wav", "clip.wav")

    # The whole mix, decoded once to plain 16-bit stereo. Clicking around while
    # playing asks for a new stretch every click: decoding each one fresh
    # takes a fifth of a second, cutting it from this takes a few thousandths.
    WHOLE_RATE = 44100
    WHOLE_KEEP = 3                                       # mixes kept decoded (~400MB an hour each)

    def whole_sound(self, path: str) -> str | None:
        """The decoded mix's file, or None while it's being made (started if need be)."""
        folder = os.path.join(self.root, "excerpts")
        out = os.path.join(folder, hashlib.sha1(path.encode()).hexdigest()[:20] + ".pcm")
        if os.path.exists(out):
            return out
        with self._whole_lock:
            if path in self._whole_making:
                return None
            self._whole_making.add(path)

        def make():
            partial = out + ".part"
            try:
                os.makedirs(folder, exist_ok=True)
                done = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-f", "s16le",
                                       "-ac", "2", "-ar", str(self.WHOLE_RATE), partial],
                                      capture_output=True)
                if done.returncode == 0:
                    os.replace(partial, out)
                    kept = sorted((os.path.getmtime(os.path.join(folder, n)), n)
                                  for n in os.listdir(folder) if n.endswith(".pcm"))
                    for _, old in kept[:-self.WHOLE_KEEP]:
                        os.remove(os.path.join(folder, old))
                else:                                    # cutting fresh each time still works
                    print("Couldn't decode the whole mix:", done.stderr.decode(errors="replace")[-300:])
            except OSError as exc:
                print("Couldn't decode the whole mix:", exc)
            finally:
                if os.path.exists(partial):
                    os.remove(partial)
                with self._whole_lock:
                    self._whole_making.discard(path)
        threading.Thread(target=make, daemon=True).start()
        return None

    def _cut_whole(self, whole: str, start: float, seconds: float, out: str) -> None:
        """`seconds` from `start` of the decoded mix, as a WAV; silence past the end."""
        import wave
        frame = 4                                        # 2 channels x 2 bytes
        first = int(round(start * self.WHOLE_RATE))
        count = int(round(seconds * self.WHOLE_RATE))
        with open(whole, "rb") as f:
            f.seek(first * frame)
            data = f.read(count * frame)
        data += b"\0" * (count * frame - len(data))
        with wave.open(out, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(self.WHOLE_RATE)
            w.writeframes(data)

    def _find_transitions(self, token) -> dict:
        """Roughly where the mix moves from one record to the next (a few seconds' work)."""
        path = self._resolve(token, "audio file")

        def make():
            try:
                return {"times": transitions.find_transitions(transitions.decode(path))}
            except ValueError as exc:
                raise BadRequest(str(exc))
        return self._transitions.get_or(path, make)

    @staticmethod
    def _preview_start(d: dict, starts: list[float]) -> float:
        """The clip the preview should show: the one picked on the page."""
        try:
            i = int(d.get("preview_index", 0))
        except (TypeError, ValueError, OverflowError):
            i = 0
        return starts[i] if 0 <= i < len(starts) else starts[0]

    # ── preview and export jobs ──────────────────────────────────────────
    def _filename(self, d: dict, suffix: str) -> str:
        episode = str(d.get("episode", "")).strip() or "00.00"
        artist = " ".join(str(d.get("artist", "")).split()) or "Untitled"
        return gv.sanitise_filename(f"Dive In {episode} - {artist}{suffix}")

    def _sources(self, d: dict, count: int) -> list[str]:
        """For each clip: "photo" (the designed still) or "video" (camera footage)."""
        raw = d.get("sources") or []
        if not isinstance(raw, list):
            raise BadRequest("The clip sources weren't understood.")
        out = [str(s) for s in raw[:count]] + ["photo"] * max(0, count - len(raw))
        if any(s not in ("photo", "video") for s in out):
            raise BadRequest("Each clip is either the photo or the video.")
        return out

    def _footage_for(self, d: dict, i: int, start: float, seconds: float):
        """(match, video path) for a footage clip, or a plain reason it can't be one."""
        token = d.get("audio")
        if token not in self._footage:
            raise BadRequest(f"Clip {i + 1} uses the video: press Find the mix first.")
        videos, matches = self._footage[token]
        if not matches:
            raise BadRequest(f"This mix wasn't found in that footage, so clip {i + 1} "
                             f"can't use the video.")
        for m in matches:
            if m["mix_from"] - 0.01 <= start and start + seconds <= m["mix_to"] + 0.01:
                return m, videos[m["video"]]
        covered = " and ".join(f"{self._clock(m['mix_from'])}–{self._clock(m['mix_to'])}"
                               for m in matches)
        raise BadRequest(f"Clip {i + 1} ({self._clock(start)}) wasn't all filmed. The footage "
                         f"covers {covered}. Move it, or switch it to the photo.")

    def _footage_crop(self, d: dict, i: int) -> dict:
        """Clip i's framing of the footage: position (0-1 each way) and zoom (out to the whole picture, in to 2)."""
        crops = d.get("footage_crops")
        crop = crops[i] if isinstance(crops, list) and i < len(crops) \
            and isinstance(crops[i], dict) else {}

        def number(key, default, low, high):
            try:
                value = float(crop.get(key, default))
            except (TypeError, ValueError, OverflowError):
                value = default
            return min(max(value if math.isfinite(value) else default, low), high)
        return {"cx": number("cx", 0.5, 0, 1), "cy": number("cy", 0.5, 0, 1),
                "zoom": number("zoom", 1.0, footage_clip.MIN_ZOOM, footage_clip.MAX_ZOOM)}

    @staticmethod
    def _footage_look(d: dict) -> dict:
        """Which parts of the Dive In look go on the footage. All of them unless switched off."""
        chosen = d.get("footage_look")
        chosen = chosen if isinstance(chosen, dict) else {}
        return {k: bool(chosen.get(k, True)) for k in LOOK_OPTIONS}

    @staticmethod
    def _brightness(d: dict) -> float:
        """The footage brightness slider (-100 to +100) as a gain: +50 is 1.5x."""
        chosen = d.get("footage_look")
        try:
            value = float((chosen or {}).get("brightness", 0)) if isinstance(chosen, dict) else 0.0
        except (TypeError, ValueError, OverflowError):
            value = 0.0
        value = value if math.isfinite(value) else 0.0
        return 1.0 + min(max(value, -100.0), 100.0) / 100.0

    def _look_maker(self, d, cfg, mix, start, seconds, fps, own=False):
        """
        Makes the look and graphics for a clip's frames, or None if every part
        is off. `mix` is the sound the ghost and rings follow (None: a clip
        with no sound, so they stay still).
        """
        options = self._footage_look(d)
        rings = cfg["glyph"]["mode"] == "rings"
        graphics = rings or any(cfg[p]["enabled"] for p in ("logo", "tape", "name"))
        if not any(options.values()) and not graphics:
            return None
        episode = str(d.get("episode", "")).strip() or "00.00"
        analysis = None
        if mix is not None and (rings or (options["ghost"] and cfg["twitch"]["enabled"])):
            # The rings move with the music, and the ghost jumps on the hits,
            # found exactly as for the photo clips.
            sr = cfg["audio"]["sample_rate"]
            if own and seconds > LONG_CLIP:
                sr = LONG_CLIP_RATE                       # a long clip's sound, kept small in memory
            try:
                analysis = analyse(decode_excerpt(mix, start, seconds, sr), sr, fps, cfg, episode)
            except ValueError:
                if not own:
                    raise
                analysis = None          # its sound stops before this bit: the ghost holds still
        scene = Scene(cfg, None, str(d.get("artist", "")), episode) if graphics else None

        def make(w, h):
            drawn = Graphics(scene, w, h, analysis) if scene is not None else None
            return FootageLook(cfg, episode, w, h, options, analysis, graphics=drawn)
        return make

    def _footage_clip(self, d, cfg, match, video, start, seconds, out, width=None,
                      progress=None, crop=None) -> dict:
        """Cut one footage clip, then measure its sync. Returns that measurement."""
        mix = self._resolve(d.get("audio"), "audio file")
        lut = self.lut_path if match.get("log") and d.get("lut", True) \
            and os.path.isfile(self.lut_path) else None
        video_t, confirmed = footage_clip.fine_tune(match, video, self.footage_cache, mix,
                                                    start, seconds)
        fps = footage_clip.frame_rate(video)
        camera_sound = footage_clip.render(video, video_t, mix, start, match.get("rate", 1.0),
                                           seconds, out, cfg, fps, lut=lut, width=width,
                                           progress=progress, **(crop or {}),
                                           look=self._look_maker(d, cfg, mix, start, seconds, fps),
                                           gain=self._brightness(d))
        try:
            off_by = footage_clip.measure(out, camera_sound, seconds)
        finally:
            if os.path.exists(camera_sound):
                os.remove(camera_sound)
        checked = off_by is not None
        return {"checked": checked, "off_by": round(off_by or 0.0, 4), "confirmed": confirmed,
                "in_sync": checked and abs(off_by) < 1 / fps}

    def _start(self, d: dict, preview: bool):
        if not d.get("audio") and d.get("clips"):
            return self._start_clips(d, preview)
        if not d.get("audio"):
            raise BadRequest("Choose the camera footage, or the mix's audio file, first.")
        cfg = self._config(d)
        starts = self._starts(d)
        self._resolve(d.get("audio"), "audio file")
        sources = self._sources(d, len(starts))
        seconds_each = cfg["audio"]["clip_seconds"]
        footage = {i: self._footage_for(d, i, start, seconds_each)     # fail now, not mid-job
                   for i, (start, source) in enumerate(zip(starts, sources)) if source == "video"}
        has_photo = False
        if d.get("photo"):
            try:
                self._photo(d.get("photo"))
                has_photo = True
            except BadRequest:
                if "photo" in sources:
                    raise
                # Footage clips only: a photo that's gone doesn't matter.
        if "photo" in sources and not has_photo:
            n = sources.index("photo") + 1
            raise BadRequest(f"Choose a photo first: clip {n} uses the photo.")
        files: list = []
        sync: list = []

        def work(progress):
            folder = tempfile.mkdtemp(dir=self.outputs)
            try:
                pick = int(d.get("preview_index", 0))
            except (TypeError, ValueError, OverflowError):
                pick = 0
            pick = pick if 0 <= pick < len(starts) else 0
            if preview and sources[pick] == "video":
                seconds = min(cfg["export"]["preview_seconds"], seconds_each)
                out = os.path.join(folder, self._filename(d, " - preview.mp4"))
                match, video = footage[pick]
                sync.append(self._footage_clip(d, cfg, match, video, starts[pick], seconds, out,
                                               width=cfg["export"]["preview_width"],
                                               progress=progress,
                                               crop=self._footage_crop(d, pick)))
                files.append(out)
                return files
            if preview:
                seconds = min(cfg["export"]["preview_seconds"], cfg["audio"]["clip_seconds"])
                samples, analysis = self._analysis(d, cfg, self._preview_start(d, starts),
                                                   cfg["audio"]["clip_seconds"])
                scene = self._scene(d, cfg, "portrait")
                out = os.path.join(folder, self._filename(d, " - preview.mp4"))
                render_video(scene, analysis, samples, cfg["audio"]["sample_rate"], out,
                             cfg, seconds, width=cfg["export"]["preview_width"],
                             progress=progress)
                files.append(out)
                return files

            seconds = cfg["audio"]["clip_seconds"]
            scene = self._scene(d, cfg, "portrait") if "photo" in sources else None
            steps = len(starts)
            for i, start in enumerate(starts):
                suffix = f" - {i + 1}.mp4" if len(starts) > 1 else ".mp4"
                if sources[i] == "video":
                    out = os.path.join(folder, self._filename(d, suffix))
                    match, video = footage[i]
                    measured = self._footage_clip(
                        d, cfg, match, video, start, seconds, out, crop=self._footage_crop(d, i),
                        progress=lambda f, m="", i=i: progress((i + f) / steps,
                            f"Clip {i + 1} of {len(starts)}: {m}"))
                    sync.append({"clip": i + 1, **measured})
                    files.append(out)
                    continue
                progress(i / steps, f"Analysing clip {i + 1} of {len(starts)}")
                try:
                    samples, analysis = self._analysis(d, cfg, start, seconds)
                except ValueError as exc:
                    raise ValueError(f"Clip {i + 1} ({self._clock(start)}): {exc}")
                out = os.path.join(folder, self._filename(d, suffix))
                render_video(scene, analysis, samples, cfg["audio"]["sample_rate"], out,
                             cfg, seconds,
                             progress=lambda f, m="", i=i: progress((i + f) / steps,
                                 f"Clip {i + 1} of {len(starts)}: {m}"))
                files.append(out)
            progress(1.0, "Finished")
            return files

        label = "Dive In preview" if preview else "Dive In export"
        job = self.jobs.submit("divein", work, label=label)
        self._files[job.id] = files
        self._sync[job.id] = sync
        return job

    def _dropped(self, d: dict) -> str:
        """
        A folder holding the videos dropped onto the page (already uploaded),
        under their own names, to read as clips like any other folder.
        """
        files = d.get("files")
        if not isinstance(files, list) or not files:
            raise BadRequest("No videos were dropped.")
        pairs = []
        for f in files:
            if not isinstance(f, dict):
                raise BadRequest("Drop the videos again.")
            path = self._resolve(f.get("token"), "video")
            name = os.path.basename(unicodedata.normalize("NFC", str(f.get("name") or "")))
            if not name or name.startswith(".") or not name.lower().endswith((".mp4", ".mov", ".m4v")):
                raise BadRequest(f"{name or 'That'} isn't a video this can use (MP4 or MOV).")
            pairs.append((path, name))
        key = hashlib.sha1(json.dumps(sorted((os.path.basename(p), n) for p, n in pairs)).encode())
        folder = os.path.join(self.dropped, key.hexdigest()[:16])
        os.makedirs(folder, exist_ok=True)
        for path, name in pairs:
            target = os.path.join(folder, name)
            if not os.path.exists(target):
                try:
                    os.link(path, target)                # the same file twice costs nothing
                except OSError:
                    shutil.copyfile(path, target)
        os.utime(folder)                                 # in use: kept longest when tidying
        return folder

    def _cover(self, d: dict):
        """Make the 1:1 JPG for SoundCloud, from just the photo."""
        if not d.get("photo"):
            raise BadRequest("Choose a photo first: the cover is made from it.")
        self._photo(d["photo"])                          # fail now, not mid-job
        cfg = self._config(d, square=True)
        files: list = []

        def work(progress):
            out = os.path.join(tempfile.mkdtemp(dir=self.outputs), self._filename(d, " - cover.jpg"))
            render_still(self._scene(d, cfg, "square"), out, cfg["square"]["jpg_quality"])
            files.append(out)
            progress(1.0, "Finished")
            return files
        job = self.jobs.submit("divein", work, label="Dive In cover")
        self._files[job.id] = files
        return job

    # ── finding the mix in camera footage ────────────────────────────────
    def _find_footage(self, d: dict):
        """Start listening for the mix in every video in a folder on this Mac."""
        if not d.get("audio"):
            raise BadRequest("Choose the mix's audio file first.")
        mix = self._resolve(d.get("audio"), "audio file")
        folder = str(d.get("folder", ""))
        videos = list_videos(folder)                     # fail now, not mid-job
        token = d["audio"]

        ticket = object()
        self._footage_latest[token] = ticket
        self._footage.pop(token, None)                   # the old folder no longer counts

        def work(progress):
            found = find_mix(mix, folder, self.footage_cache, progress, videos=videos)
            # The page plays these by number, so only the newest search's list
            # counts: an older, slower search finishing later mustn't replace it.
            if self._footage_latest.get(token) is ticket:
                self._footage[token] = (videos, found["matches"])
            return found
        job = self.jobs.submit("divein", work, label="Finding the mix in the footage")
        self._files[job.id] = []
        self._footage_jobs.add(job.id)
        return job

    # ── clips on their own, with no mix ──────────────────────────────────
    def _from_soundcloud(self, d: dict):
        """Start fetching a mix from a SoundCloud link: the same as uploading it."""
        link = soundcloud.clean_link(d.get("link"))      # fail now, not mid-job

        def work(progress):
            progress(0.0, "Getting it from SoundCloud")
            # Elsewhere until it's whole, so a failed fetch leaves nothing among the uploads.
            with tempfile.TemporaryDirectory(dir=self.root) as folder:
                path, title = soundcloud.fetch(
                    link, folder, lambda f: progress(f * 0.97, f"Getting it from SoundCloud, {f:.0%}"))
                try:
                    duration = self._duration(path)
                except BadRequest:
                    raise soundcloud.LinkError("SoundCloud sent something that isn't audio. Try again.")
                digest = hashlib.sha256()
                with open(path, "rb") as handle:
                    while chunk := handle.read(CHUNK):
                        digest.update(chunk)
                token = digest.hexdigest()[:32] + os.path.splitext(path)[1]
                final = os.path.join(self.uploads, token)
                partial = final + ".part"
                shutil.copyfile(path, partial)           # the uploads may be on another disk
                os.replace(partial, final)
            self._durations[token] = duration
            self.whole_sound(final)
            progress(1.0, "Finished")
            return {"token": token, "kind": "audio", "name": title, "duration": duration}
        job = self.jobs.submit("divein", work, label="SoundCloud mix")
        self._files[job.id] = []
        self._mix_jobs.add(job.id)
        return job

    def _read_clips(self, d: dict):
        """
        Start reading the videos in a folder on this Mac (or just the ones
        named): their length, size, whether they have sound, and where the
        picture sits if it has black bars.
        """
        videos = list_videos(str(d.get("folder", "")))   # fail now, not mid-job
        names = d.get("names")
        if isinstance(names, list) and names:
            # The Mac may spell "é" as e plus an accent, the browser as one letter.
            wanted = {unicodedata.normalize("NFC", str(n)) for n in names}
            videos = [v for v in videos
                      if unicodedata.normalize("NFC", os.path.basename(v)) in wanted]
            if not videos:
                raise BadRequest("Those videos aren't in that folder any more.")

        def one(video):
            """What's found out about one clip, or None if it can't be read."""
            try:
                probe = _probe(video)
                w, h = footage_clip._picture_size(video)
                seconds = footage_clip.clip_length(video)
                footage_clip.frame_rate(video)           # some phone clips' can't be read
            except (FootageError, ValueError):
                return None
            box = footage_clip.picture_box(video)
            return {"name": os.path.basename(video), "duration": round(seconds, 3),
                    "width": w, "height": h, "box": list(box) if box else None,
                    "sound": probe["sound"], "log": probe["log"]}

        def work(progress):
            kept, listed, skipped = [], [], []
            progress(0.0, f"Reading {len(videos)} clip{'s' if len(videos) != 1 else ''}")
            # A few at once: on a cloud drive, most of the time is spent waiting.
            with ThreadPoolExecutor(3) as pool:
                for n, (video, found) in enumerate(zip(videos, pool.map(one, videos))):
                    progress((n + 1) / len(videos), f"Read {n + 1} of {len(videos)}")
                    if found is None:
                        skipped.append(os.path.basename(video))
                    else:
                        kept.append(video)
                        listed.append(found)
            if not kept:
                raise FootageError("None of those videos could be read. Are they damaged?")
            token = hashlib.sha1(json.dumps(kept).encode()).hexdigest()[:16]
            self._clips[token] = (kept, listed)
            progress(1.0, "Finished")
            return {"token": token, "list": listed, "skipped": skipped}
        job = self.jobs.submit("divein", work, label="Reading the clips")
        self._files[job.id] = []
        self._clip_jobs.add(job.id)
        return job

    def _start_clips(self, d: dict, preview: bool):
        """Preview or export clips on their own: each whole (or a bit, to preview), with its own sound."""
        token = str(d.get("clips"))
        if token not in self._clips:
            raise BadRequest("Read the clips again: the app has restarted since they were read.")
        videos, listed = self._clips[token]
        cfg = self._config(d)

        def pick(value, fallback):
            try:
                n = int(value)
            except (TypeError, ValueError, OverflowError):
                return fallback
            return n if 0 <= n < len(videos) else fallback
        if preview:
            chosen = [pick(d.get("preview_index"), 0)]
        elif isinstance(d.get("include"), list):
            chosen = sorted({n for n in (pick(v, None) for v in d["include"]) if n is not None})
            if not chosen:
                raise BadRequest("Choose at least one clip to export.")
        else:
            chosen = list(range(len(videos)))
        try:
            preview_from = float(d.get("preview_from") or 0.0)
        except (TypeError, ValueError, OverflowError):
            preview_from = 0.0
        preview_from = preview_from if math.isfinite(preview_from) else 0.0
        files: list = []

        def work(progress):
            folder = tempfile.mkdtemp(dir=self.outputs)
            used: set[str] = set()
            for n, i in enumerate(chosen):
                clip, video = listed[i], videos[i]
                base = os.path.splitext(clip["name"])[0]
                if preview:
                    seconds = min(cfg["export"]["preview_seconds"], clip["duration"])
                    start = min(max(preview_from, 0.0), clip["duration"] - seconds)
                    name = f"{base} - preview.mp4"
                else:
                    seconds, start = clip["duration"], 0.0
                    name, k = f"{base}.mp4", 2
                    # a.mp4 and a.mov both make "a"; and on a Mac, A and a are one file.
                    while self._same_name(name) in used:
                        name, k = f"{base} ({k}).mp4", k + 1
                used.add(self._same_name(name))
                out = os.path.join(folder, name)
                self._own_clip(d, cfg, i, video, clip, start, seconds, out,
                               width=cfg["export"]["preview_width"] if preview else None,
                               progress=lambda f, m="", n=n: progress(
                                   (n + f) / len(chosen),
                                   f"Clip {n + 1} of {len(chosen)}: {m}" if len(chosen) > 1 else m))
                files.append(out)
            progress(1.0, "Finished")
            return files

        job = self.jobs.submit("divein", work, label="Clip preview" if preview else "Clips export")
        self._files[job.id] = files
        self._clip_exports.add(job.id)
        return job

    def _clip_thumb(self, h):
        """A small picture of a clip, from a moment in, without its black bars."""
        query = parse_qs(urlparse(h.path).query)
        token = query.get("clips", [""])[0]
        videos, listed = self._clips.get(token, ([], []))
        try:
            i = int(query.get("video", [""])[0])
            if i < 0:
                raise IndexError
            video, clip = videos[i], listed[i]
        except (ValueError, IndexError):
            return h._error(404, "No such clip. Choose the footage again.")

        def make():
            at = min(1.0, clip["duration"] / 2)
            crop = "crop={2}:{3}:{0}:{1},".format(*clip["box"]) if clip["box"] else ""
            result = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{at:.3f}", "-i", video,
                                     "-frames:v", "1", "-vf",
                                     f"{crop}scale=-2:180:force_original_aspect_ratio=decrease,"
                                     "scale='min(iw,320)':-2",
                                     "-q:v", "4", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
                                    capture_output=True)
            return result.stdout if result.returncode == 0 and result.stdout else None
        body = self._thumbs.get_or((token, i), make)
        if body is None:
            return h._error(404, "That clip's picture couldn't be read. Is the drive plugged in?")
        return h._send(200, body, "image/jpeg")

    @staticmethod
    def _same_name(name: str) -> str:
        """A file name as the Mac's disk compares it: capitals and accent spellings alike."""
        return unicodedata.normalize("NFC", name).casefold()

    def _own_clip(self, d, cfg, i, video, clip, start, seconds, out, width=None, progress=None):
        """One clip (or a stretch of it), with the look and its own sound."""
        lut = self.lut_path if clip["log"] and d.get("lut", True) \
            and os.path.isfile(self.lut_path) else None
        fps = footage_clip.frame_rate(video)
        look = self._look_maker(d, cfg, video if clip["sound"] else None, start, seconds, fps,
                                own=True)
        footage_clip.render(video, start, None, 0.0, 1.0, seconds, out, cfg, fps, lut=lut,
                            width=width, progress=progress, look=look, box=clip["box"],
                            gain=self._brightness(d), **self._footage_crop(d, i))

    def _locate_folder(self, h):
        """Where a folder dropped on the page lives: the browser only gives its name and contents."""
        d = self._read_json(h)
        files = d.get("files") if isinstance(d.get("files"), list) else []
        files = [{"name": str(f.get("name")), "size": int(f.get("size", -1))}
                 for f in files[:20] if isinstance(f, dict) and f.get("name")]
        folder = folders.locate_folder(str(d.get("name") or "") or None, files)
        if not folder:
            return h._error(404, "Couldn't find that folder on this Mac. Click the box to choose it instead.")
        return h._json(200, {"folder": folder})

    def _footage_video(self, h):
        """One of the searched videos, by number, for the page to play."""
        # A <video> on another website sends no Origin header, but browsers
        # do say where a request came from in Sec-Fetch-Site.
        if h.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return h._error(403, "Only Dive In itself can show the footage.")
        query = parse_qs(urlparse(h.path).query)
        if query.get("clips"):
            videos = self._clips.get(query["clips"][0], ([], []))[0]
        else:
            videos = self._footage.get(query.get("audio", [""])[0], ([], []))[0]
        try:
            path = videos[int(query.get("video", [""])[0])]
        except (ValueError, IndexError):
            return h._error(404, "No such video. Choose the footage again.")
        if int(query["video"][0]) < 0 or not os.path.isfile(path):
            return h._error(404, "No such video. Is the drive plugged in?")
        return h._send_file(path, "video/mp4", os.path.basename(path))

    def _job_payload(self, job) -> dict:
        data = job.as_dict()
        if job.id in self._footage_jobs and job.status == "done":
            data["footage"] = job.result
        if job.id in self._clip_jobs and job.status == "done":
            data["clips"] = job.result
        if job.id in self._mix_jobs and job.status == "done":
            data["audio"] = job.result
        if job.id in self._sync and job.status in ("done", "error"):
            data["sync"] = self._sync[job.id]
        files = self._files.get(job.id, [])
        data["files"] = [{"name": os.path.basename(p),
                          "url": f"/api/divein/jobs/{job.id}/files/{i}",
                          "size": os.path.getsize(p) if os.path.exists(p) else 0}
                         for i, p in enumerate(files)] if job.status in ("done", "error") else []
        if data.get("error"):
            data["error"] = _scrub_paths(data["error"])
        data["zip_url"] = (f"/api/divein/jobs/{job.id}/zip"
                           if job.status == "done" and len(files) > 1 else None)
        return data

    def _zip_route(self, h, job_id: str):
        """Every file from an export, in one zip."""
        job = self.jobs.get(job_id)
        if job is None or not self._files.get(job.id):
            return h._error(404, "No such job.")
        if job.status != "done":
            return h._error(409, "That isn't finished yet.")
        import zipfile
        folder = os.path.dirname(self._files[job.id][0])
        zpath = os.path.join(folder, "Dive In.zip")
        # Built once, under a lock, into a temporary file that's renamed when
        # complete — so two clicks at once can't be handed a half-written zip.
        with self._zip_lock:
            if not os.path.exists(zpath):
                partial = zpath + ".part"
                # Videos are already compressed: storing them is as small and faster.
                with zipfile.ZipFile(partial, "w", zipfile.ZIP_STORED) as archive:
                    for path in self._files[job.id]:
                        archive.write(path, arcname=os.path.basename(path))
                os.replace(partial, zpath)
        first = os.path.basename(self._files[job.id][0])
        name = re.sub(r"( - \d+)?\.(mp4|jpg)$", "", first) + ".zip"
        if job.id in self._clip_exports:
            name = "Clips.zip"
        return h._send_file(zpath, "application/zip", name, "attachment")

    def _job_route(self, h, rest: str):
        if rest.endswith("/zip"):
            return self._zip_route(h, rest[:-len("/zip")])
        job_id, _, tail = rest.partition("/files/")
        job = self.jobs.get(job_id)
        if job is None or job.id not in self._files:
            return h._error(404, "No such job.")
        if not tail:
            return h._json(200, self._job_payload(job))
        if job.status not in ("done", "error"):
            return h._error(409, "That isn't finished yet.")
        try:
            n = int(tail)
            if n < 0:
                raise IndexError
            path = self._files[job.id][n]
        except (ValueError, IndexError):
            return h._error(404, "No such file.")
        kind = "image/jpeg" if path.endswith(".jpg") else "video/mp4"
        return h._send_file(path, kind, os.path.basename(path))
