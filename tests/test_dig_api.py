"""
Tests for The Dig's own endpoints: the live preview (drawn by the same engine
that makes the video), what you hear, the artwork choice, and remembering the
list between visits.
"""
import io
import json
import os
import struct
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import pytest
from PIL import Image

import generate_video as gv
from app.server import DFIServer, create_server
from tests.test_batch_api import post_json, wait
from tests.test_server import get, post_form

ART = (200, 40, 40)
DEFAULT_ART = (20, 60, 220)


@pytest.fixture
def server(tmp_path):
    fallback = tmp_path / "default.png"
    Image.new("RGB", (300, 300), DEFAULT_ART).save(fallback)
    srv = create_server(host="127.0.0.1", port=0, work_dir=str(tmp_path / "work"),
                        config_overrides={"fallback_path": str(fallback)})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.base_url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield srv
    srv.shutdown()
    srv.server_close()


def make_mp3(path, seconds=5, cover=None):
    gv.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi",
            "-i", f"sine=frequency=440:duration={seconds}", "-ac", "2", "-ar", "44100",
            str(path)], "test audio")
    if cover is not None:
        from mutagen.id3 import APIC, ID3
        buffer = io.BytesIO()
        cover.save(buffer, format="PNG")
        tags = ID3()
        tags.add(APIC(encoding=3, mime="image/png", type=3, desc="Cover", data=buffer.getvalue()))
        tags.save(str(path))
    return path


@pytest.fixture(scope="module")
def covered(tmp_path_factory):
    return make_mp3(tmp_path_factory.mktemp("m") / "covered.mp3",
                    cover=Image.new("RGB", (400, 400), ART)).read_bytes()


@pytest.fixture(scope="module")
def bare(tmp_path_factory):
    return make_mp3(tmp_path_factory.mktemp("m") / "bare.mp3").read_bytes()


def add(server, audio):
    return json.load(post_form(server, "/api/inspect", fields={},
                               files={"audio": ("t.mp3", audio)}))


def fetch(server, path, **params):
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    return urllib.request.urlopen(f"{server.base_url}{path}?{query}", timeout=30)


def image(response):
    return Image.open(io.BytesIO(response.read())).convert("RGBA")


def close(a, b, by=12):
    return all(abs(x - y) <= by for x, y in zip(a, b))


def status_of(call):
    with pytest.raises(urllib.error.HTTPError) as caught:
        call()
    return caught.value.code, json.load(caught.value)["error"]


# -- the artwork choice --------------------------------------------------

def test_the_dfi_artwork_can_be_used_even_though_the_track_has_a_cover(server, covered):
    """What was missing: a track with the wrong cover had to be stripped by hand."""
    token = add(server, covered)["upload_token"]
    job = post_json(server, "/api/batch", {"preview": True, "items": [
        {"upload_token": token, "track": "A", "artist": "B", "artwork": "dfi"},
        {"upload_token": token, "track": "C", "artist": "D"}]})
    done = wait(server, job["id"])
    assert [i["status"] for i in done["items"]] == ["done", "done"]
    colours = []
    for item in done["items"]:
        video = os.path.join(server.render_service.work_dir, item["filename"])
        with open(video, "wb") as handle:
            handle.write(get(server, item["download_url"]).read())
        still = video + ".png"
        gv.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", "1", "-i", video,
                "-frames:v", "1", still], "still")
        colours.append(Image.open(still).convert("RGB").getpixel((432 // 2, 540 // 2 + 60)))
    assert close(colours[0], DEFAULT_ART, 25)
    assert close(colours[1], ART, 25)


def test_the_preview_disc_follows_the_artwork_choice(server, covered):
    token = add(server, covered)["upload_token"]
    own = Image.new("RGB", (50, 50), (10, 200, 90))
    buffer = io.BytesIO()
    own.save(buffer, format="PNG")
    mine = json.load(post_form(server, "/api/upload", fields={},
                               files={"artwork": ("mine.png", buffer.getvalue())}))["upload_token"]
    for choice, colour in (("cover", ART), ("dfi", DEFAULT_ART), (mine, (10, 200, 90))):
        disc = image(fetch(server, "/api/dig/disc", audio=token, art=choice))
        assert disc.size == (830, 830)
        assert close(disc.getpixel((415, 120)), (*colour, 255))
        assert disc.getpixel((2, 2))[3] == 0                 # round
        assert disc.getpixel((415, 415))[3] < 40             # with its hole


def test_the_dfi_disc_needs_no_track_so_an_empty_page_can_show_it(server):
    assert close(image(fetch(server, "/api/dig/disc", art="dfi")).getpixel((415, 120)),
                 (*DEFAULT_ART, 255))


def test_the_thumbnail_shows_the_same_choice(server, covered):
    token = add(server, covered)["upload_token"]
    thumb = image(fetch(server, "/api/dig/art", audio=token, art="dfi"))
    assert thumb.width == thumb.height <= 200
    assert close(thumb.getpixel((20, 20)), (*DEFAULT_ART, 255))


def test_asking_for_a_cover_a_track_does_not_have_is_a_404(server, bare):
    token = add(server, bare)["upload_token"]
    assert status_of(lambda: fetch(server, "/api/dig/art", audio=token, art="cover"))[0] == 404


def test_beatports_blank_cover_is_spotted(server, tmp_path):
    """Beatport puts this grey headphones image in files that have no artwork."""
    from app.inspector import BEATPORT_BLANK
    blank = Image.new("L", (12, 12))
    blank.putdata(BEATPORT_BLANK)
    blank = blank.resize((849, 849), Image.BICUBIC).convert("RGB")
    audio = make_mp3(tmp_path / "blank.mp3", cover=blank).read_bytes()
    info = add(server, audio)
    assert info["artwork_source"] == "embedded" and info["blank_cover"] is True


def test_a_real_cover_is_not_mistaken_for_a_blank_one(server, covered):
    assert add(server, covered)["blank_cover"] is False


def test_artwork_that_is_not_an_image_is_refused_when_chosen_not_at_render(server):
    code, message = status_of(lambda: post_form(server, "/api/upload", fields={},
                                                files={"artwork": ("a.heic", b"not an image")}))
    assert code == 400
    assert "JPG or PNG" in message


# -- the rest of the live preview ----------------------------------------

def test_the_caption_layer_is_the_one_the_video_gets(server):
    layer = image(fetch(server, "/api/dig/layer", track="Nickel", artist="Nooncat"))
    expected = gv.build_static_layer(server.make_config(), "Nickel", "Nooncat")
    assert layer.size == (1080, 1350)
    assert layer.tobytes() == expected.tobytes()


def test_letters_the_font_cannot_draw_are_reported(server):
    cfg = server.make_config()
    if not cfg.font_path:
        pytest.skip("the brand font isn't installed")
    warned = fetch(server, "/api/dig/layer", track="Москва", artist="B").headers["X-Dig-Missing"]
    assert "М" in urllib.parse.unquote(warned)
    assert not fetch(server, "/api/dig/layer", track="Nickel", artist="B").headers["X-Dig-Missing"]


def test_the_waveform_comes_ready_made(server, bare):
    token = add(server, bare)["upload_token"]
    wave = json.load(fetch(server, "/api/dig/peaks", audio=token))
    assert abs(wave["duration"] - 5) < 0.2
    assert len(wave["peaks"]) == 600
    assert all(0 <= p <= 1 for p in wave["peaks"])


def test_what_you_hear_is_the_stretch_that_will_be_rendered(server, bare):
    token = add(server, bare)["upload_token"]
    wav = fetch(server, "/api/dig/clip", audio=token, start="2").read()
    assert wav[:4] == b"RIFF"
    rate = struct.unpack("<I", wav[24:28])[0]
    seconds = (len(wav) - 44) / (rate * 4)
    assert abs(seconds - 3) < 0.15                           # the track ends: so does the clip


def test_a_file_that_is_there_but_unreadable_is_not_called_gone(server):
    """The page forgets tracks that are gone, so this mustn't look the same."""
    path = os.path.join(server.render_service.uploads_dir, "junk.mp3")
    with open(path, "wb") as handle:
        handle.write(b"not audio")
    assert status_of(lambda: fetch(server, "/api/dig/peaks", audio="junk.mp3"))[0] == 422


def test_files_the_app_no_longer_has_say_so(server):
    for path in ("/api/dig/peaks", "/api/dig/clip", "/api/dig/disc"):
        code, _ = status_of(lambda p=path: fetch(server, p, audio="gone.mp3", art="cover", start="0"))
        assert code == 404


@pytest.mark.parametrize("token", ["../server.py", "/etc/passwd", ".hidden", "a/b.mp3"])
def test_a_token_cannot_reach_outside_the_uploads(server, token):
    assert status_of(lambda: fetch(server, "/api/dig/clip", audio=token, start="0"))[0] == 404


# -- making files --------------------------------------------------------

def test_one_track_rendered_alone_keeps_its_number_in_the_list(server, bare):
    token = add(server, bare)["upload_token"]
    job = post_json(server, "/api/batch", {"preview": True, "items": [
        {"upload_token": token, "track": "Nickel", "artist": "Nooncat", "position": 3}]})
    done = wait(server, job["id"])
    assert done["items"][0]["filename"] == "03 Nooncat - Nickel.mp4"


def test_the_zip_gathers_videos_made_at_different_times(server, bare):
    token = add(server, bare)["upload_token"]
    jobs = [wait(server, post_json(server, "/api/batch", {"preview": True, "items": [
        {"upload_token": token, "track": name, "artist": "X", "position": n}]})["id"])
        for n, name in ((1, "One"), (2, "Two"))]
    files = ",".join(f"{j['id']}:0" for j in reversed(jobs))   # the list as it stands now
    response = fetch(server, "/api/dig/zip", files=files)
    assert 'filename="The Dig.zip"' in response.headers["Content-Disposition"]
    names = zipfile.ZipFile(io.BytesIO(response.read())).namelist()
    assert names == ["01 X - Two.mp4", "02 X - One.mp4"]


def test_the_zip_keeps_each_tracks_number_when_one_above_it_is_left_out(server, bare):
    token = add(server, bare)["upload_token"]
    job = wait(server, post_json(server, "/api/batch", {"preview": True, "items": [
        {"upload_token": token, "track": "Two", "artist": "X", "position": 2}]})["id"])
    response = fetch(server, "/api/dig/zip", files=f"{job['id']}:0:2")
    assert zipfile.ZipFile(io.BytesIO(response.read())).namelist() == ["02 X - Two.mp4"]


def test_a_missing_file_is_named_by_its_number_in_the_list(server):
    request = urllib.request.Request(
        server.base_url + "/api/batch", method="POST", headers={"Content-Type": "application/json"},
        data=json.dumps({"items": [{"upload_token": "gone.mp3", "position": 4}]}).encode())
    assert "Track 4" in status_of(lambda: urllib.request.urlopen(request))[1]


def test_moving_a_track_renumbers_its_download_without_another_render(server, bare):
    token = add(server, bare)["upload_token"]
    item = wait(server, post_json(server, "/api/batch", {"preview": True, "items": [
        {"upload_token": token, "track": "One", "artist": "X"}]})["id"])["items"][0]
    moved = get(server, item["download_url"] + "?n=4").headers["Content-Disposition"]
    assert 'filename="04 X - One.mp4"' in moved


def test_two_tracks_with_the_same_name_keep_their_own_videos(server, covered, bare):
    """E.g. a track and its instrumental tagged the same, rendered one at a time."""
    videos = []
    for audio in (covered, bare):
        token = add(server, audio)["upload_token"]
        item = wait(server, post_json(server, "/api/batch", {"preview": True, "items": [
            {"upload_token": token, "track": "Same", "artist": "Name"}]})["id"])["items"][0]
        videos.append(item["download_url"])
    assert get(server, videos[0]).read() != get(server, videos[1]).read()


def test_a_zip_of_videos_that_are_gone_says_so(server):
    assert status_of(lambda: fetch(server, "/api/dig/zip", files="nope:0"))[0] == 404


def test_a_blank_artist_is_left_off_the_video_rather_than_called_unknown(server, bare):
    token = add(server, bare)["upload_token"]
    job = post_json(server, "/api/batch", {"preview": True, "items": [
        {"upload_token": token, "track": "Nickel", "artist": " "}]})
    item = wait(server, job["id"])["items"][0]
    assert item["status"] == "done"
    assert item["artist"] == ""
    assert item["filename"] == "01 Nickel.mp4"


# -- remembering the list ------------------------------------------------

def test_tracks_are_kept_between_runs_of_the_real_app(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    srv = DFIServer(("127.0.0.1", 0), None)
    try:
        assert not srv.render_service.uploads_dir.startswith(srv.render_service.work_dir)
        kept = os.path.join(srv.render_service.uploads_dir, "a.mp3")
        with open(kept, "wb") as handle:
            handle.write(b"x")
        srv.render_service.cleanup()
        assert os.path.exists(kept)
    finally:
        srv.server_close()


def test_evening_the_volume_reaches_what_you_hear_and_the_video(server, bare, tmp_path):
    token = add(server, bare)["upload_token"]
    levels = []
    for level in (None, "1"):
        path = tmp_path / f"{level}.wav"
        path.write_bytes(fetch(server, "/api/dig/clip", audio=token, start="0", level=level).read())
        levels.append(gv.measure_loudness(str(path), 0, 5)[0])
    assert abs(levels[0] - levels[1]) > 1
    for level, heard in ((False, levels[0]), (True, levels[1])):
        item = wait(server, post_json(server, "/api/batch", {"preview": True, "level": level, "items": [
            {"upload_token": token, "track": "A", "artist": "B"}]})["id"])["items"][0]
        video = tmp_path / f"{level}.mp4"
        video.write_bytes(get(server, item["download_url"]).read())
        assert abs(gv.measure_loudness(str(video), 0, 3)[0] - heard) < 0.8
