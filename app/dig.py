"""
The Dig's live preview, and the other things its page asks for while you work.

Everything shown comes from the engine that makes the video: the record, the
logo and caption, and the exact stretch of sound. So what you see and hear on
the page can't drift from what gets rendered.

All under /api/dig/, all read-only: uploading and rendering live in server.py.
"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import threading
import zipfile
from urllib.parse import parse_qs, quote, urlparse

import numpy as np
from PIL import Image

import generate_video as gv
from app.divein.api import _LRU
from app.divein.compose import missing_glyphs

THUMB = 160                  # the little records in the list, at 2x
WAVE_POINTS = 600            # enough for the widest waveform on the page
CLIPS_KEPT = 40              # stretches of sound kept on disk for replaying


class NotHere(Exception):
    """Something the app doesn't have (any more). Becomes a 404."""


class Unreadable(Exception):
    """It's there, but it can't be used. Becomes a 422: the page must not forget it."""


def record_for(audio_path: str | None, choice: str, cfg: gv.RenderConfig,
               resolve) -> Image.Image:
    """
    The picture for an artwork choice: "cover" (the track's own), "dfi" (the
    default), or the token of an image of your own.
    """
    if choice == "dfi":
        if not cfg.fallback_path:
            raise NotHere("The DFI artwork is missing from the app's assets folder.")
        return Image.open(cfg.fallback_path).convert("RGBA")
    if choice == "cover":
        art = gv.extract_embedded_artwork(audio_path) if audio_path else None
        if art is None:
            raise NotHere("That track has no cover of its own.")
        return art
    path = resolve(choice)
    if path is None:
        raise NotHere("That image needs choosing again.")
    return Image.open(path).convert("RGBA")


def waveform(path: str, points: int = WAVE_POINTS) -> dict:
    """How loud the track is, start to end, as `points` values from 0 to 1."""
    rate = 4000
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1",
         "-ar", str(rate), "-f", "s16le", "pipe:1"], capture_output=True)
    x = np.frombuffer(result.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if result.returncode != 0 or x.size == 0:
        raise Unreadable("This file can't be read as audio. It may be damaged: "
                         "try downloading it again.")
    duration = x.size / rate
    if x.size < points:
        x = np.pad(x, (0, points - x.size))
    edges = np.linspace(0, x.size, points + 1).astype(int)
    rms = np.sqrt(np.add.reduceat(x * x, edges[:-1]) / np.diff(edges))
    peaks = np.clip(rms / (float(np.percentile(rms, 99)) or 1.0), 0, 1)
    return {"duration": duration, "peaks": [round(float(v), 3) for v in peaks]}


class DigService:
    """Answers /api/dig/ for the server."""

    def __init__(self, server):
        self.server = server
        self.clips = os.path.join(server.render_service.work_dir, "dig-clips")
        self._discs = _LRU(24)
        self._thumbs = _LRU(200)
        self._waves = _LRU(100)
        self._lock = threading.Lock()

    def handle(self, h, path: str) -> None:
        routes = {"art": self._art, "disc": self._disc, "layer": self._layer,
                  "peaks": self._peaks, "clip": self._clip, "zip": self._zip}
        route = routes.get(path[len("/api/dig/"):])
        if route is None:
            return h._error(404, "Not found.")
        query = {k: v[0] for k, v in parse_qs(urlparse(h.path).query).items()}
        try:
            return route(h, query)
        except NotHere as exc:
            return h._error(404, str(exc))
        except Unreadable as exc:
            return h._error(422, str(exc))
        except (gv.RenderError, OSError, ValueError) as exc:
            return h._error(400, str(exc) or "That couldn't be shown.")

    # -- pictures ---------------------------------------------------------
    def _picture(self, h, query):
        """(a key for remembering it, the function that makes the picture)."""
        choice = query.get("art") or "dfi"
        audio = h._resolve_token(query.get("audio", ""))
        if choice == "cover" and audio is None:
            raise NotHere("That track isn't in the app any more. Add it again.")
        cfg = self.server.make_config()
        key = (audio if choice == "cover" else None, choice, cfg.fallback_path)
        return key, cfg, lambda: record_for(audio, choice, cfg, h._resolve_token)

    @staticmethod
    def _png(picture: Image.Image) -> bytes:
        buffer = io.BytesIO()
        picture.save(buffer, format="PNG", compress_level=1)   # quick: it never leaves the Mac
        return buffer.getvalue()

    def _art(self, h, query):
        key, _, make = self._picture(h, query)

        def thumb():
            art = make().convert("RGB")
            side = min(art.size)
            left, top = (art.width - side) // 2, (art.height - side) // 2
            art = art.crop((left, top, left + side, top + side)).resize((THUMB, THUMB), Image.LANCZOS)
            buffer = io.BytesIO()
            art.save(buffer, format="JPEG", quality=85)
            return buffer.getvalue()
        h._send(200, self._thumbs.get_or(key, thumb), "image/jpeg")

    def _disc(self, h, query):
        key, cfg, make = self._picture(h, query)

        def disc():
            record = gv.make_record(make(), cfg.circle_diameter, cfg.hole_diameter)
            return self._png(gv.blurred_record(record, cfg))
        h._send(200, self._discs.get_or(key, disc), "image/png")

    def _layer(self, h, query):
        cfg = self.server.make_config()
        track, artist = query.get("track", ""), query.get("artist", "")
        missing = []
        if cfg.font_path:
            missing = missing_glyphs((track + artist).upper(),
                                     {"name": {"font": os.path.basename(cfg.font_path)}})
        h._send(200, self._png(gv.build_static_layer(cfg, track, artist)), "image/png",
                {"X-Dig-Missing": quote("".join(missing))})

    # -- sound ------------------------------------------------------------
    def _audio(self, h, query) -> str:
        path = h._resolve_token(query.get("audio", ""))
        if path is None:
            raise NotHere("That track isn't in the app any more. Add it again.")
        try:
            os.utime(path)                               # in use: kept longest when tidying
        except OSError:
            pass
        return path

    def _peaks(self, h, query):
        path = self._audio(h, query)
        h._json(200, self._waves.get_or(path, lambda: waveform(path)))

    def _clip(self, h, query):
        """The stretch of sound the video will have, cut as the render cuts it."""
        path = self._audio(h, query)
        start = max(0.0, gv.parse_timecode(query.get("start", "0")))
        level = query.get("level") == "1"
        cfg = self.server.make_config(level=level)
        seconds = cfg.clip_length_seconds
        os.makedirs(self.clips, exist_ok=True)
        name = hashlib.sha1(f"{path}|{start:.2f}|{seconds}|{level}".encode()).hexdigest()[:20] + ".wav"
        out = os.path.join(self.clips, name)
        if not os.path.exists(out):
            partial = f"{out}.{threading.get_ident()}.part"
            gain = gv.clip_gain(path, start, seconds, cfg.loudness_target)
            gv.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", path,
                    "-map", "0:a:0", "-t", str(seconds), "-af", f"volume={gain:.2f}dB", "-ac", "2", "-ar", "44100",
                    "-f", "wav", partial], "Cutting the clip")
            os.replace(partial, out)
            with self._lock:                             # the last few are plenty
                kept = sorted((e for e in os.scandir(self.clips) if e.name.endswith(".wav")),
                              key=lambda e: e.stat().st_mtime)
                for old in kept[:-CLIPS_KEPT]:
                    os.remove(old.path)
        h._send_file(out, "audio/wav", "clip.wav")

    # -- the finished videos, together ------------------------------------
    def _zip(self, h, query):
        """
        Videos from any number of renders, in one zip: files=job:item:number,...
        (the number is its place in the list; its place here, if not given).
        """
        videos = []
        for place, part in enumerate(query.get("files", "").split(","), start=1):
            job_id, index, number = (part.split(":") + ["", ""])[:3]
            number = int(number) if number.isdigit() and 1 <= int(number) <= 999 else place
            job = self.server.jobs.get(job_id)
            results = getattr(job, "results", None) or []
            if not index.isdigit() or int(index) >= len(results):
                raise NotHere("Those videos are gone: the app was restarted. Render them again.")
            result = results[int(index)]
            if result.status != "done" or not os.path.isfile(result.output_path or ""):
                raise NotHere("One of those videos isn't finished. Render it again.")
            videos.append((result.output_path,
                           gv.output_filename(result.item.artist, result.item.track, number)))
        buffer = io.BytesIO()
        # Videos are already compressed; storing them is faster and the same size.
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
            for path, name in videos:
                archive.write(path, arcname=name)
        h._send(200, buffer.getvalue(), "application/zip",
                {"Content-Disposition": 'attachment; filename="The Dig.zip"'})
