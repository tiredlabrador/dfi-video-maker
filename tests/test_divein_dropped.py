"""
Videos dropped onto the page are copied into the app and read from there, so
they work from anywhere (Google Drive included), not just where the app looks.
"""
import json
import os
import time
import urllib.error

import pytest

import generate_video as gv
from app.divein.api import tidy_dropped
from tests.test_divein_api import post_json, raw_upload, server, wait      # noqa: F401


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("v") / "c.mp4"
    gv.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:r=25:d=2",
            "-f", "lavfi", "-i", "sine=d=2", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
            "-shortest", str(path)], "clip")
    return path.read_bytes()


def drop(server, files):
    return post_json(server, "/api/divein/dropped", {"files": files})["folder"]


def test_dropped_videos_become_clips_under_their_own_names(server, clip):
    a = raw_upload(server, "video", "Dom%20Option%201.mp4", clip)["token"]
    b = raw_upload(server, "video", "b.mov", clip + b"")["token"]
    folder = drop(server, [{"token": a, "name": "Dom Option 1.mp4"}, {"token": b, "name": "b.mov"}])
    assert sorted(os.listdir(folder)) == ["Dom Option 1.mp4", "b.mov"]
    job = wait(server, post_json(server, "/api/divein/clips", {"folder": folder})["id"])
    assert job["status"] == "done", job.get("error")
    assert [c["name"] for c in job["clips"]["list"]] == ["Dom Option 1.mp4", "b.mov"]


def test_the_same_drop_twice_is_the_same_folder(server, clip):
    a = raw_upload(server, "video", "a.mp4", clip)["token"]
    assert drop(server, [{"token": a, "name": "a.mp4"}]) == drop(server, [{"token": a, "name": "a.mp4"}])


@pytest.mark.parametrize("files", [
    [], None, [{"token": "nope.mp4", "name": "a.mp4"}], [{"token": "../x", "name": "a.mp4"}],
    "x", [{"name": "a.mp4"}]])
def test_anything_else_is_refused(server, files):
    with pytest.raises(urllib.error.HTTPError) as caught:
        drop(server, files)
    assert caught.value.code == 400


@pytest.mark.parametrize("name", ["../../evil.mp4", "/etc/x.mp4", ".hidden.mp4", "a/b.mp4", "notes.txt"])
def test_a_name_cannot_put_a_file_anywhere_else(server, clip, name):
    a = raw_upload(server, "video", "a.mp4", clip)["token"]
    try:
        folder = drop(server, [{"token": a, "name": name}])
    except urllib.error.HTTPError as caught:
        assert caught.code == 400
        return
    for n in os.listdir(folder):
        assert "/" not in n and not n.startswith(".") and n.lower().endswith((".mp4", ".mov", ".m4v"))


def test_a_video_upload_is_checked_for_size_only_not_as_audio(server):
    assert raw_upload(server, "video", "x.mp4", b"\x00" * 100)["token"].endswith(".mp4")


def test_old_drops_are_tidied_away(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    for d in (old, new):
        d.mkdir()
        (d / "a.mp4").write_bytes(b"x")
    past = time.time() - 40 * 86400
    os.utime(old, (past, past))
    tidy_dropped(str(tmp_path))
    assert not old.exists() and new.exists()
