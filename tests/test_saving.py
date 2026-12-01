"""Tests for saving finished videos straight into a folder, e.g. the week's folder in Drive."""
import json
import os
import urllib.error
import urllib.request

import pytest

from app.divein import folders
from tests.test_batch_api import media, post_json, upload, wait      # noqa: F401
from tests.test_dig_api import bare, make_mp3, server                # noqa: F401


def refusal(server, path, payload):
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, path, payload)
    return caught.value.code, json.load(caught.value)


@pytest.fixture
def made(server, bare):
    token = upload(server, bare)
    return wait(server, post_json(server, "/api/batch", {"preview": True, "items": [
        {"upload_token": token, "track": n, "artist": "X"} for n in ("One", "Two")]})["id"])["id"]


def test_videos_land_in_the_folder_with_their_numbers_now(server, made, tmp_path):
    out = tmp_path / "Wk 3"
    out.mkdir()
    reply = post_json(server, "/api/save", {"folder": str(out), "files": [
        {"job": made, "index": 1, "n": 1}, {"job": made, "index": 0, "n": 2}]})
    assert reply["saved"] == ["01 X - Two.mp4", "02 X - One.mp4"]
    assert sorted(os.listdir(out)) == ["01 X - Two.mp4", "02 X - One.mp4"]
    assert (out / "01 X - Two.mp4").stat().st_size > 1000


def test_nothing_is_replaced_without_being_asked(server, made, tmp_path):
    (tmp_path / "01 X - One.mp4").write_bytes(b"theirs")
    ask = {"folder": str(tmp_path), "files": [{"job": made, "index": 0, "n": 1},
                                              {"job": made, "index": 1, "n": 2}]}
    code, reply = refusal(server, "/api/save", ask)
    assert code == 409 and reply["exists"] == ["01 X - One.mp4"]
    assert (tmp_path / "01 X - One.mp4").read_bytes() == b"theirs"
    assert not (tmp_path / "02 X - Two.mp4").exists()          # all or nothing
    post_json(server, "/api/save", {**ask, "replace": True})
    assert (tmp_path / "01 X - One.mp4").stat().st_size > 1000


def test_a_folder_that_has_gone_says_so(server, made, tmp_path):
    code, reply = refusal(server, "/api/save", {"folder": str(tmp_path / "gone"),
                                                "files": [{"job": made, "index": 0}]})
    assert code == 400 and "folder" in reply["error"]


@pytest.mark.parametrize("folder", ["", "relative", None, 5])
def test_only_a_real_folder_will_do(server, made, folder):
    assert refusal(server, "/api/save", {"folder": folder, "files": [{"job": made, "index": 0}]})[0] == 400


@pytest.mark.parametrize("files", [[], None, [{"job": "nope", "index": 0}], [{"job": "x"}], ["x"]])
def test_videos_that_are_gone_say_so(server, tmp_path, files):
    assert refusal(server, "/api/save", {"folder": str(tmp_path), "files": files})[0] in (400, 404)
    assert os.listdir(tmp_path) in ([], ["default.png", "work"], ["work", "default.png"])


def test_another_website_cannot_save_files(server, made, tmp_path):
    request = urllib.request.Request(server.base_url + "/api/save", method="POST",
                                     headers={"Content-Type": "application/json", "Origin": "https://evil.com"},
                                     data=json.dumps({"folder": str(tmp_path), "files": []}).encode())
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(request)
    assert caught.value.code == 403


def test_the_video_processors_files_save_too(server, tmp_path):
    made_file = tmp_path / "Dive In - 1.mp4"
    made_file.write_bytes(b"video")
    job = server.jobs.submit("divein", lambda progress: None)
    job.wait(5)
    server.divein._files[job.id] = [str(made_file)]
    out = tmp_path / "out"
    out.mkdir()
    assert post_json(server, "/api/save", {"folder": str(out), "files": [{"job": job.id, "index": 0}]}) \
        ["saved"] == ["Dive In - 1.mp4"]
    assert (out / "Dive In - 1.mp4").read_bytes() == b"video"


def test_choosing_the_folder_asks_for_the_right_thing(server, monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(folders, "choose_folder", lambda start=None, prompt="": asked.append((start, prompt)) or "/x")
    assert post_json(server, "/api/choose-save-folder", {"start": str(tmp_path)}) == {"folder": "/x"}
    assert asked[0][0] == str(tmp_path) and "save" in asked[0][1].lower()
