"""
Looking inside an audio file before rendering it.

Two things matter here. The obvious one is convenience: reading the title and
artist out of the file's tags saves typing them. The one that actually earns
its keep is showing you the artwork the video *will* use, before you commit —
that check is what caught a "TORRENT DAY" advertising banner embedded as the
cover art of a bootleg, which would otherwise have gone out on Instagram.
"""
from __future__ import annotations

import base64
import io

import generate_video as gv


# Beatport's grey headphones, embedded in files that have no artwork, shrunk to
# 12x12 shades of grey. A cover this close to it is no cover at all.
BEATPORT_BLANK = [
    53, 53, 52, 53, 53, 53, 53, 53, 52, 53, 53, 52,
    58, 59, 58, 58, 58, 58, 59, 58, 58, 58, 58, 58,
    65, 67, 65, 64, 64, 65, 68, 64, 64, 64, 64, 64,
    73, 77, 74, 78, 115, 129, 129, 117, 78, 72, 71, 71,
    80, 86, 82, 134, 101, 79, 83, 100, 134, 82, 80, 77,
    86, 135, 121, 125, 87, 88, 89, 89, 124, 121, 135, 86,
    86, 141, 123, 115, 88, 88, 89, 89, 113, 123, 141, 86,
    79, 124, 114, 124, 80, 80, 84, 80, 122, 114, 123, 77,
    72, 92, 96, 109, 74, 72, 77, 74, 109, 95, 88, 71,
    64, 67, 64, 64, 64, 64, 67, 64, 64, 64, 64, 64,
    57, 58, 57, 57, 57, 57, 58, 57, 57, 57, 57, 57,
    52, 52, 52, 52, 52, 52, 52, 52, 52, 52, 52, 52,
]


DAMAGED = "This file can't be read as audio. It may be damaged: try downloading it again."


def is_blank_cover(art) -> bool:
    """Whether a track's embedded cover is just the shop's "no artwork" picture."""
    from PIL import Image
    small = art.convert("RGB").resize((12, 12), Image.BOX)
    grey = small.convert("L").tobytes()
    colour = max(max(abs(r - g), abs(g - b)) for r, g, b in
                 zip(*(band.tobytes() for band in small.split())))
    off = sum(abs(a - b) for a, b in zip(grey, BEATPORT_BLANK)) / len(BEATPORT_BLANK)
    return colour <= 10 and off <= 6


def is_image(content: bytes) -> bool:
    """Whether this is a picture the engine can open (checked when chosen, not at render)."""
    from PIL import Image
    try:
        Image.open(io.BytesIO(content)).load()
    except Exception:                               # noqa: BLE001
        return False
    return True


def _duration_label(seconds: float) -> str:
    minutes, remainder = divmod(int(round(seconds)), 60)
    return f"{minutes}:{remainder:02d}"


def inspect_audio(path: str, has_override_artwork: bool = False,
                  fallback_available: bool = True, fallback_path: str | None = None) -> dict:
    """
    Report what we can learn about one audio file.

    Never raises for a bad file: an unreadable file is a normal thing for a
    person to pick by mistake, so it comes back as `readable: False` with a
    message rather than as a crash.
    """
    result = {
        "readable": True,
        "error": "",
        "track": "",
        "artist": "",
        "duration": 0.0,
        "duration_label": "0:00",
        "has_artwork": False,
        "artwork_source": "none",
        "artwork_preview": "",
        "blank_cover": False,
    }

    try:
        tags = gv.read_audio_tags(path) or {}
    except Exception as exc:                        # noqa: BLE001
        tags = {}
        result["readable"] = False
        result["error"] = DAMAGED
        print(f"Couldn't read a track: {exc}")

    result["track"] = (tags.get("title") or "").strip()
    result["artist"] = (tags.get("artist") or "").strip()

    try:
        from mutagen import File as MutagenFile
        media = MutagenFile(path)
        if media is None:
            result["readable"] = False
            result["error"] = result["error"] or (
                "That file is not audio we can read. Try an MP3, WAV, FLAC or M4A."
            )
        elif getattr(media, "info", None) is not None:
            result["duration"] = float(getattr(media.info, "length", 0.0) or 0.0)
            result["duration_label"] = _duration_label(result["duration"])
    except Exception as exc:                        # noqa: BLE001
        result["readable"] = False
        result["error"] = result["error"] or DAMAGED
        print(f"Couldn't read a track: {exc}")      # the detail, in the Terminal window

    # Which artwork will the finished video actually use? Same order as the
    # engine, so what is shown here is what gets rendered.
    if has_override_artwork:
        result["artwork_source"] = "override"
        result["has_artwork"] = True
    else:
        embedded = None
        try:
            embedded = gv.extract_embedded_artwork(path)
        except Exception:                           # noqa: BLE001
            embedded = None
        if embedded is not None:
            result["has_artwork"] = True
            result["artwork_source"] = "embedded"
            result["artwork_preview"] = _thumbnail_data_url(embedded)
            result["blank_cover"] = is_blank_cover(embedded)
        elif fallback_available or fallback_path:
            result["artwork_source"] = "fallback"
            if fallback_path:                       # show the design it will get
                try:
                    from PIL import Image
                    with Image.open(fallback_path) as fallback:
                        result["artwork_preview"] = _thumbnail_data_url(fallback)
                except Exception:                   # noqa: BLE001
                    pass
        else:
            result["artwork_source"] = "none"

    return result


def _thumbnail_data_url(image, size: int = 320) -> str:
    """Shrink artwork to something a web page can show inline."""
    from PIL import Image

    if not isinstance(image, Image.Image):
        try:
            image = Image.open(io.BytesIO(image))
        except Exception:                           # noqa: BLE001
            return ""
    thumb = image.convert("RGB").copy()
    thumb.thumbnail((size, size), Image.LANCZOS)
    buffer = io.BytesIO()
    thumb.save(buffer, format="JPEG", quality=82)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"
