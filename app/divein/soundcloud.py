"""
Using a mix from a SoundCloud link, unlisted ones included, rather than a file.

yt-dlp does the fetching. If the track has downloads switched on it gets the
file that was uploaded; otherwise the best quality SoundCloud streams.
"""
from __future__ import annotations

import os
import re
import time
from urllib.parse import parse_qs, urlsplit

HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"}
PAUSE = 2                    # seconds before a second try


class LinkError(ValueError):
    """Something about the link a person needs to know. Shown on the page."""


def clean_link(text) -> str:
    """The SoundCloud link in `text`, or a LinkError. Only SoundCloud: nothing else is ever fetched."""
    link = str(text or "").strip()
    if "://" not in link:
        link = "https://" + link
    try:
        parts = urlsplit(link)
        fine = (parts.scheme in ("http", "https") and parts.netloc.lower() in HOSTS
                and len(parts.path) > 1 and not any(c.isspace() for c in link))
    except ValueError:
        fine = False
    if not fine:
        raise LinkError("That isn't a SoundCloud link. Use Share, then Copy link, on the track.")
    return parts._replace(scheme="https", netloc=parts.netloc.lower()).geturl()


def _with_secret(link: str) -> str:
    """A private link's other spelling (?secret_token=s-x) as the one yt-dlp reads (/s-x)."""
    parts = urlsplit(link)
    secret = parse_qs(parts.query).get("secret_token", [""])[0]
    if not re.fullmatch(r"s-[A-Za-z0-9]+", secret):
        return link
    return parts._replace(path=f"{parts.path.rstrip('/')}/{secret}", query="").geturl()


def fetch(link: str, folder: str, progress) -> tuple[str, str]:
    """Save the track's sound into `folder`: (its path, its title). `progress(0 to 1)` as it goes."""
    for last in (False, True):
        try:
            return _fetch_once(link, folder, progress)
        except LinkError:
            raise
        except Exception as exc:                         # noqa: BLE001 - turned into words below
            print("SoundCloud:", exc, flush=True)        # the detail, in the Terminal window
            said = _explain(str(exc))
            if last or not said.startswith(UNEXPECTED):  # a wrong link is wrong however often it's tried
                raise LinkError(said)
            time.sleep(PAUSE)
    raise AssertionError("unreachable")


def _fetch_once(link: str, folder: str, progress) -> tuple[str, str]:
    try:
        import yt_dlp
        from yt_dlp.networking import HEADRequest
    except ImportError:
        raise LinkError("The app needs updating to use SoundCloud links: close it and run it again.")

    def hook(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        done = (d["fragment_index"] / d["fragment_count"]
                if d.get("fragment_count") and d.get("fragment_index") is not None
                else d.get("downloaded_bytes", 0) / total if total else 0)
        progress(min(1.0, max(0.0, done)))

    options = {
        "format": "download/bestaudio", "noplaylist": True, "quiet": True, "no_warnings": True,
        "noprogress": True, "logger": _Quiet(), "socket_timeout": 20, "cachedir": False,
        "outtmpl": os.path.join(folder, "mix.%(ext)s"), "progress_hooks": [hook],
        "concurrent_fragment_downloads": 4,
        "allowed_extractors": ["soundcloud$"],           # one track: no playlists, no other sites
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        if urlsplit(link).netloc == "on.soundcloud.com":           # a short link: see where it goes
            link = clean_link(ydl.urlopen(HEADRequest(link)).url)
        info = ydl.extract_info(_with_secret(link))
        path = info["requested_downloads"][0]["filepath"]
        return path, str(info.get("title") or "SoundCloud mix")


class _Quiet:
    """yt-dlp's chatter: the message that matters is raised anyway."""
    def debug(self, message): pass
    def info(self, message): pass
    def warning(self, message): pass
    def error(self, message): pass


UNEXPECTED = "SoundCloud wouldn't hand that track over"


def _explain(detail: str) -> str:
    low = detail.lower()
    if "404" in low:
        return "SoundCloud has no track at that link. If it's private, copy its link again with Share."
    if "no suitable extractor" in low or "unsupported url" in low:
        return "That link isn't a single track. Open the mix on SoundCloud and copy its own link."
    if any(w in low for w in ("resolve host", "name or service", "nodename", "timed out", "network is")):
        return "SoundCloud couldn't be reached. Are you online?"
    if "drm" in low or "403" in low or "geo" in low:
        return "SoundCloud won't let that track be fetched. Download the file and drop it here instead."
    reason = re.split(r"\(caused by|; please report|\. You may|https?://", detail)[0]
    reason = re.sub(r"^ERROR:\s*|\[[^\]]*\]\s*", "", reason).strip(" .:")[:160]
    return f"{UNEXPECTED} ({reason or 'no reason given'}). Try again, or drop the file here instead."
