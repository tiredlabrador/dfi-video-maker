"""
Tests for using a mix from a SoundCloud link. Nothing here goes online: the
fetch itself is yt-dlp's job, so it's swapped for one that writes a file.
"""
import os
import urllib.error

import pytest

from app.divein import soundcloud
from app.divein.soundcloud import LinkError, clean_link
from tests.test_divein_api import media, post_json, server, wait      # noqa: F401

SECRET = "https://soundcloud.com/dontfallinldn/dive-in-series-06-max/s-6s2FUTy6l6X"


@pytest.mark.parametrize("text, link", [
    ("https://on.soundcloud.com/oC2cfrI7VrlPKA8Xy8", "https://on.soundcloud.com/oC2cfrI7VrlPKA8Xy8"),
    ("  soundcloud.com/a/b ", "https://soundcloud.com/a/b"),
    ("http://m.soundcloud.com/a/b", "https://m.soundcloud.com/a/b"),
    (SECRET + "?si=1&utm_source=clipboard", SECRET + "?si=1&utm_source=clipboard"),
    ("https://soundcloud.com/a/b?secret_token=s-x", "https://soundcloud.com/a/b?secret_token=s-x"),
])
def test_soundcloud_links_are_understood(text, link):
    assert clean_link(text) == link


@pytest.mark.parametrize("text", [
    "", "hello", "https://example.com/soundcloud.com/a", "https://soundcloud.com.evil.com/a/b",
    "https://evil.com@127.0.0.1/a", "https://soundcloud.com@evil.com/a", "file:///etc/passwd",
    "ftp://soundcloud.com/a/b", "https://soundcloud.com", "https://soundcloud.com:8080/a/b", None, 5])
def test_anything_else_is_refused_before_going_online(text):
    with pytest.raises(LinkError):
        clean_link(text)


def test_a_link_becomes_the_mix(server, media, monkeypatch):
    def fake(link, folder, progress):
        assert link == SECRET
        path = os.path.join(folder, "mix.mp3")
        with open(path, "wb") as handle:
            handle.write(media[0])
        progress(0.5)
        return path, "Dive in Series 01.06 - Max"
    monkeypatch.setattr(soundcloud, "fetch", fake)
    job = wait(server, post_json(server, "/api/divein/soundcloud", {"link": SECRET})["id"])
    assert job["status"] == "done"
    mix = job["audio"]
    assert mix["name"] == "Dive in Series 01.06 - Max"
    assert abs(mix["duration"] - 30) < 0.2
    assert os.path.isfile(os.path.join(server.divein.uploads, mix["token"]))
    assert not [n for n in os.listdir(server.divein.uploads) if os.path.isdir(
        os.path.join(server.divein.uploads, n))]           # nothing left half-done


def test_a_link_that_fails_says_why_and_leaves_nothing_behind(server, monkeypatch):
    def fake(link, folder, progress):
        raise LinkError("SoundCloud has no track at that link.")
    monkeypatch.setattr(soundcloud, "fetch", fake)
    job = wait(server, post_json(server, "/api/divein/soundcloud", {"link": SECRET})["id"])
    assert job["status"] == "error" and "no track" in job["error"]
    assert os.listdir(server.divein.uploads) == []


def test_a_bad_link_is_refused_straight_away(server):
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/soundcloud", {"link": "https://example.com/a"})
    assert caught.value.code == 400
