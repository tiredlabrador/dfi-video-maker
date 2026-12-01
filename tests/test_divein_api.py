"""
Tests for the Dive In part of the local server, over real HTTP.

Covers the test area's own uploads (which must cope with whole mixes, far
bigger than a single track), the live still, the moving preview and the export.
"""
import io
import json
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import pytest
from PIL import Image

import generate_video as gv
from app.server import create_server


@pytest.fixture
def server(tmp_path):
    srv = create_server(host="127.0.0.1", port=0, work_dir=str(tmp_path))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.base_url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    folder = tmp_path_factory.mktemp("divein-media")
    mix = folder / "mix.mp3"
    gv.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", "sine=frequency=55:duration=30", "-ac", "2", "-ar", "44100",
            str(mix)], "test mix")
    photo = folder / "dj.jpg"
    y, x = np.mgrid[0:1200, 0:1600]
    Image.fromarray(np.stack([x % 256, y % 256, (x * y) % 256], 2).astype(np.uint8)) \
        .save(photo, quality=90)
    return mix.read_bytes(), photo.read_bytes()


def raw_upload(server, kind, name, body, headers=None):
    merged = {"Content-Type": "application/octet-stream", "X-Filename": name}
    merged.update(headers or {})
    req = urllib.request.Request(f"{server.base_url}/api/divein/upload?kind={kind}",
                                 data=body, headers=merged, method="POST")
    return json.load(urllib.request.urlopen(req, timeout=60))


def post_json(server, path, payload, raw=False):
    req = urllib.request.Request(server.base_url + path, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    response = urllib.request.urlopen(req, timeout=120)
    return response if raw else json.load(response)


def get(server, path):
    return urllib.request.urlopen(server.base_url + path, timeout=60)


def design(photo, audio=None, **kw):
    d = {"photo": photo, "artist": "Artist\nName", "episode": "02.01",
         "crop": {"zoom": 1, "cx": 0.5, "cy": 0.5}, "glyph": "rings",
         "twitch": True, "overrides": {}}
    if audio:
        d.update(audio=audio, starts="0:05", clip_seconds=1)
    d.update(kw)
    return d


def wait(server, job_id, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = json.load(get(server, f"/api/divein/jobs/{job_id}"))
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.2)
    raise AssertionError("job never finished")


# ── uploads ─────────────────────────────────────────────────────────────
def test_a_photo_upload_reports_its_size(server, media):
    _, photo = media
    info = raw_upload(server, "photo", "dj.jpg", photo)
    assert info["token"] and (info["width"], info["height"]) == (1600, 1200)


def test_an_audio_upload_reports_its_length(server, media):
    mix, _ = media
    info = raw_upload(server, "audio", "mix.mp3", mix)
    assert info["duration"] == pytest.approx(30, abs=0.5)


def test_a_whole_mix_is_not_refused_for_being_big(server):
    """
    A two-hour mix can be 300MB; the rest of the app refuses anything over
    100MB. The Dive In upload streams to disk instead, so size isn't the issue.
    Junk bytes, so this fails for being unreadable — the point is it isn't 413.
    """
    body = b"\0" * (110 * 1024 * 1024)
    with pytest.raises(urllib.error.HTTPError) as caught:
        raw_upload(server, "audio", "huge.mp3", body)
    assert caught.value.code == 400
    assert "couldn't be read" in caught.value.read().decode()


def test_a_file_that_is_not_a_photo_says_so(server):
    with pytest.raises(urllib.error.HTTPError) as caught:
        raw_upload(server, "photo", "x.jpg", b"definitely not a picture")
    assert caught.value.code == 400
    assert "photo" in caught.value.read().decode().lower()


def test_an_unknown_upload_kind_is_refused(server):
    with pytest.raises(urllib.error.HTTPError) as caught:
        raw_upload(server, "spreadsheet", "x.csv", b"a,b")
    assert caught.value.code == 400


# ── the live still ──────────────────────────────────────────────────────
def test_the_still_comes_back_as_a_4_by_5_jpg(server, media):
    _, photo = media
    token = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    response = post_json(server, "/api/divein/still", design(token), raw=True)
    assert response.headers["Content-Type"] == "image/jpeg"
    assert Image.open(io.BytesIO(response.read())).size == (1080, 1350)


def test_the_still_can_show_the_square_version(server, media):
    _, photo = media
    token = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    response = post_json(server, "/api/divein/still", design(token, format="square"), raw=True)
    assert Image.open(io.BytesIO(response.read())).size == (1080, 1080)


def test_the_still_can_show_a_moment_in_the_audio(server, media):
    """Scrubbing to a time shows the coil as it is at that moment."""
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    # Debug stays off in both, so any difference comes from the audio moment.
    rest = post_json(server, "/api/divein/still", design(p), raw=True).read()
    moment = post_json(server, "/api/divein/still", design(p, a, time=0.5),
                       raw=True).read()
    assert rest != moment


def test_a_misspelt_setting_is_reported_plainly(server, media):
    _, photo = media
    token = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/still",
                  design(token, overrides={"ghost": {"opactiy": 0.3}}), raw=True)
    assert caught.value.code == 400
    assert "ghost.opactiy" in caught.value.read().decode()


def test_a_bad_token_is_refused(server):
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/still", design("../../etc/passwd"), raw=True)
    assert caught.value.code == 400


def test_the_defaults_are_available_for_the_tuning_box(server):
    data = json.load(get(server, "/api/divein/defaults"))
    assert data["defaults"]["ghost"]["opacity"] == 0.45
    assert "fonts" in data


# ── preview and export ──────────────────────────────────────────────────
def test_the_moving_preview_is_a_small_mp4(server, media):
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    job = post_json(server, "/api/divein/preview",
                    design(p, a, overrides={"export": {"preview_seconds": 1}}))
    done = wait(server, job["id"])
    assert done["status"] == "done", done.get("error")
    f = done["files"][0]
    assert f["name"].endswith(".mp4")
    data = get(server, f["url"]).read()
    assert data[4:8] == b"ftyp"


def test_export_makes_one_video_per_start_time_and_only_videos(server, media):
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    job = post_json(server, "/api/divein/export", design(p, a, starts="0:02, 0:10"))
    done = wait(server, job["id"])
    assert done["status"] == "done", done.get("error")
    names = [f["name"] for f in done["files"]]
    assert [n[-4:] for n in names] == [".mp4", ".mp4"]
    assert all(n.startswith("Dive In 02.01 - Artist Name") for n in names)


def test_the_cover_is_made_on_its_own_from_just_a_photo(server, media):
    """No mix, no footage, no clips: the 1:1 JPG for SoundCloud."""
    p = raw_upload(server, "photo", "dj.jpg", media[1])["token"]
    done = wait(server, post_json(server, "/api/divein/cover", design(p))["id"])
    assert done["status"] == "done", done.get("error")
    assert [f["name"] for f in done["files"]] == ["Dive In 02.01 - Artist Name - cover.jpg"]
    made = Image.open(io.BytesIO(get(server, done["files"][0]["url"]).read()))
    assert made.size == (1080, 1080) and made.format == "JPEG"


def test_the_cover_is_the_same_whatever_shape_the_videos_are(server, media):
    p = raw_upload(server, "photo", "dj.jpg", media[1])["token"]
    made = [get(server, wait(server, post_json(server, "/api/divein/cover", design(p, aspect=a))["id"])
                ["files"][0]["url"]).read() for a in ("4:5", "9:16")]
    assert made[0] == made[1]


@pytest.mark.parametrize("photo", [None, "gone.jpg"])
def test_a_cover_without_its_photo_is_refused_straight_away(server, photo):
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/cover", design(photo))
    assert caught.value.code == 400 and "photo" in caught.value.read().decode().lower()


def test_a_start_time_that_cannot_be_read_is_refused_before_rendering(server, media):
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/export", design(p, a, starts="0:05, banana"))
    assert caught.value.code == 400
    assert "banana" in caught.value.read().decode()


def test_a_start_after_the_end_of_the_mix_fails_with_a_readable_message(server, media):
    """Refused before rendering (it used to fail partway through the job)."""
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/export", design(p, a, starts="5:00"))
    assert caught.value.code == 400
    assert "after the end" in caught.value.read().decode()


def test_export_without_audio_is_refused(server, media):
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/export", design(p))
    assert caught.value.code == 400
    assert "audio" in caught.value.read().decode().lower()


def test_the_existing_app_is_untouched(server):
    """The test area adds routes; the original ones still answer as before."""
    assert json.load(get(server, "/api/health"))["ok"] is True
    assert b"DFI" in get(server, "/").read()


def test_another_website_cannot_use_the_dive_in_routes(server):
    req = urllib.request.Request(f"{server.base_url}/api/divein/upload?kind=audio",
                                 data=b"x", method="POST",
                                 headers={"Origin": "https://evil.example.com"})
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(req, timeout=10)
    assert caught.value.code == 403


# ── found in review ─────────────────────────────────────────────────────
def test_a_name_with_curly_quotes_or_polish_letters_still_downloads(server, media):
    """
    The filename went raw into a header that only allows Latin-1, so the
    download connection died. ’, –, Ł and emoji all triggered it.
    """
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    job = post_json(server, "/api/divein/preview",
                    design(p, a, artist="Mike’s Müller – DJ 😀",
                           overrides={"export": {"preview_seconds": 1}}))
    done = wait(server, job["id"])
    assert done["status"] == "done", done.get("error")
    f = done["files"][0]
    assert "Mike’s Müller – DJ 😀" in f["name"], "the name is kept as typed"
    assert get(server, f["url"]).read()[4:8] == b"ftyp"


def test_an_upload_name_with_curly_quotes_arrives_intact(server, media):
    """The page sends the name percent-encoded, since browsers refuse others."""
    _, photo = media
    from urllib.parse import quote
    info = raw_upload(server, "photo", quote("Dom’s photo.jpg"), photo)
    assert info["name"] == "Dom’s photo.jpg"


@pytest.mark.parametrize("bad", [
    {"crop": {"zoom": None, "cx": 0.5, "cy": 0.5}},
    {"crop": [1, 2, 3]},
    {"time": "abc"},
    {"overrides": {"tape": {"text": ""}}},
    {"overrides": {"glyph": {"rings": {"count": 0}}}},
    {"overrides": {"glyph": {"bars": {"count": 0}}}},
    {"overrides": {"accents": {"yellow": "yellow"}}},
    {"overrides": {"canvas": {"width": 0}}},
    {"overrides": {"canvas": {"fps": 0}}},
    {"overrides": {"grain": {"pool": 1000}}},
])
def test_bad_values_get_a_plain_answer_not_a_dropped_connection(server, media, bad):
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    body = design(p, a, **({} if "time" not in bad else {}))
    body.update(bad)
    if "time" not in body:
        body["time"] = 1.0
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/still", body, raw=True)
    assert caught.value.code == 400
    message = json.loads(caught.value.read())["error"]
    assert message and "Traceback" not in message and "/private/" not in message


def test_an_unexpected_failure_still_gets_an_answer(server, media, monkeypatch):
    """Anything unforeseen comes back as a 500 with a message, never silence."""
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    import app.divein.api as api
    def boom(*a, **k):
        raise RuntimeError("something odd")
    monkeypatch.setattr(api.Scene, "frame", boom)
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/still", design(p), raw=True)
    assert caught.value.code == 500
    assert "something odd" in json.loads(caught.value.read())["error"]


def test_tuning_cannot_silently_fight_the_page_controls(server, media):
    """Glyph style, twitch and clip length are set by the page; say so."""
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/still",
                  design(p, overrides={"glyph": {"mode": "bars"}}), raw=True)
    assert caught.value.code == 400
    assert "Style" in caught.value.read().decode()


def test_a_start_time_past_the_end_is_refused_before_anything_renders(server, media):
    """
    Previously the export rendered the good clips, hit the bad one, failed,
    and offered nothing. Now it's caught up front and named.
    """
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/export", design(p, a, starts="0:02, 0:05, 9:00"))
    assert caught.value.code == 400
    assert "9:00" in caught.value.read().decode()


@pytest.mark.parametrize("bad", ["inf", "nan", "-0:05"])
def test_nonsense_start_times_are_refused(server, media, bad):
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/export", design(p, a, starts=bad))
    assert caught.value.code == 400


def test_scrubbing_to_a_time_shows_that_exact_frame(server, media):
    """The slider steps in 1/30s; 4.0333s must be frame 121, not 120."""
    from app.divein.api import frame_at
    assert frame_at(4.0333, 30, 25.0) == 121
    assert frame_at(0.0333, 30, 25.0) == 1
    assert frame_at(30.0, 30, 25.0) == 749


def test_the_still_warns_about_letters_the_font_lacks(server, media):
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    response = post_json(server, "/api/divein/still", design(p, artist="Жора"), raw=True)
    from urllib.parse import unquote
    assert "Ж" in unquote(response.headers.get("X-Divein-Warning", ""))


def test_a_stale_still_request_is_skipped(server, media):
    """While dragging, only the newest picture matters; older ones are dropped."""
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    newer = post_json(server, "/api/divein/still", design(p, seq=10), raw=True)
    assert newer.status == 200
    older = post_json(server, "/api/divein/still", design(p, seq=9), raw=True)
    assert older.status == 204


# ── colour choice and the fast drag preview ─────────────────────────────
def test_the_colour_can_be_chosen(server, media):
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    img = Image.open(io.BytesIO(post_json(server, "/api/divein/still",
                                          design(p, colour="green"), raw=True).read()))
    a = np.asarray(img.convert("RGB")).astype(int)
    green = (a[..., 1] > 230) & (a[..., 0] < 90) & (a[..., 2] < 40)
    assert green.sum() > 2000                      # tape and coil


def test_an_unknown_colour_is_refused(server, media):
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/still", design(p, colour="purple"), raw=True)
    assert caught.value.code == 400


def test_the_layers_image_is_a_transparent_png(server):
    """No photo needed: it's what goes on top of the photo in the drag draft."""
    response = post_json(server, "/api/divein/layers",
                         {"artist": "A", "episode": "02.01", "format": "square",
                          "colour": "red", "glyph": "rings", "overrides": {}}, raw=True)
    assert response.headers["Content-Type"] == "image/png"
    img = Image.open(io.BytesIO(response.read()))
    assert img.mode == "RGBA" and img.size == (1080, 1080)


def test_a_reloaded_page_still_gets_its_previews(server, media):
    """
    Found by Dom: the server remembered the highest request number it had seen,
    so after a page reload (whose count starts again at 1) every preview was
    treated as stale and skipped. Each open page now keeps its own count.
    """
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    before = post_json(server, "/api/divein/still", design(p, seq=250, client="page-a"), raw=True)
    assert before.status == 200
    reloaded = post_json(server, "/api/divein/still", design(p, seq=1, client="page-b"), raw=True)
    assert reloaded.status == 200
    # Within one page, an older request is still dropped.
    stale = post_json(server, "/api/divein/still", design(p, seq=200, client="page-a"), raw=True)
    assert stale.status == 204


def test_the_motion_can_follow_volume_instead_of_kicks(server, media):
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    ok = post_json(server, "/api/divein/still", design(p, a, time=1.0, motion="level"), raw=True)
    assert ok.status == 200
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/still", design(p, a, time=1.0, motion="vibes"), raw=True)
    assert caught.value.code == 400


@pytest.mark.parametrize("style", ["bars", "line"])
def test_the_retired_bar_and_line_styles_are_refused(server, media, style):
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/still", design(p, glyph=style), raw=True)
    assert caught.value.code == 400


# ── making it easier to use ─────────────────────────────────────────────
@pytest.fixture(scope="module")
def two_part_mix(tmp_path_factory):
    """Ten quiet seconds, then ten loud ones."""
    folder = tmp_path_factory.mktemp("twopart")
    path = folder / "mix.wav"
    t = np.arange(20 * 44100) / 44100
    tone = 0.6 * np.sin(2 * np.pi * 110 * t)
    tone[: 10 * 44100] *= 0.05
    from app.divein.render import write_wav
    write_wav(np.stack([tone, tone], 1).astype(np.float32), 44100, str(path))
    return path.read_bytes()


def test_the_mix_overview_shows_where_it_is_loud(server, two_part_mix):
    token = raw_upload(server, "audio", "mix.wav", two_part_mix)["token"]
    data = json.load(get(server, f"/api/divein/overview?audio={token}"))
    assert data["duration"] == pytest.approx(20, abs=0.1)
    peaks = data["peaks"]
    assert 500 <= len(peaks) <= 2000
    half = len(peaks) // 2
    assert max(peaks) <= 1.0 and min(peaks) >= 0.0
    assert np.mean(peaks[half + 5:]) > 5 * np.mean(peaks[: half - 5])


def test_a_detailed_overview_can_be_had_for_the_close_up(server, two_part_mix):
    """The close-up shows a few minutes across the whole screen: it needs more points."""
    token = raw_upload(server, "audio", "mix.wav", two_part_mix)["token"]
    data = json.load(get(server, f"/api/divein/overview?audio={token}&per_second=10"))
    peaks = data["peaks"]
    assert len(peaks) == 200
    assert np.mean(peaks[110:]) > 5 * np.mean(peaks[:90])


@pytest.mark.parametrize("asked", ["0", "-3", "abc", "1000"])
def test_a_strange_detail_is_kept_within_bounds(server, two_part_mix, asked):
    token = raw_upload(server, "audio", "mix.wav", two_part_mix)["token"]
    data = json.load(get(server, f"/api/divein/overview?audio={token}&per_second={asked}"))
    assert 20 <= len(data["peaks"]) <= 20 * 20


def test_the_overview_of_an_unknown_file_is_refused(server):
    with pytest.raises(urllib.error.HTTPError) as caught:
        get(server, "/api/divein/overview?audio=nope.mp3")
    assert caught.value.code == 400


def test_the_preview_can_be_of_any_of_the_clips(server):
    from app.divein.api import DiveInService
    assert DiveInService._preview_start({"preview_index": 1}, [10.0, 50.0]) == 50.0
    assert DiveInService._preview_start({}, [10.0, 50.0]) == 10.0
    assert DiveInService._preview_start({"preview_index": 9}, [10.0, 50.0]) == 10.0


def test_all_the_files_download_together(server, media):
    import zipfile
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    job = post_json(server, "/api/divein/export", design(p, a, starts="0:02, 0:10"))
    done = wait(server, job["id"])
    assert done["zip_url"]
    archive = zipfile.ZipFile(io.BytesIO(get(server, done["zip_url"]).read()))
    names = archive.namelist()
    assert [n[-4:] for n in names] == [".mp4", ".mp4"]


# ── found in the second review ──────────────────────────────────────────
def test_two_download_all_requests_at_once_both_get_a_whole_zip(server, media):
    import zipfile
    from concurrent.futures import ThreadPoolExecutor
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    done = wait(server, post_json(server, "/api/divein/export",
                                  design(p, a, starts="0:02, 0:10"))["id"])
    with ThreadPoolExecutor(6) as pool:
        blobs = list(pool.map(lambda _: get(server, done["zip_url"]).read(), range(6)))
    for blob in blobs:
        assert zipfile.ZipFile(io.BytesIO(blob)).testzip() is None
        assert len(zipfile.ZipFile(io.BytesIO(blob)).namelist()) == 2


def test_the_still_shows_the_selected_clip_not_always_the_first(server, two_part_mix, media):
    """
    Clip 1 sits in the steady quiet part; clip 2 straddles the jump to loud.
    (Loudness is judged within each clip, so a steady clip reads as middling.)
    Two and a half seconds in, clip 2 is past the jump and the coil is open.
    """
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.wav", two_part_mix)["token"]
    def still(index):
        return post_json(server, "/api/divein/still",
                         design(p, a, starts="0:00, 0:08", clip_seconds=5, time=2.5,
                                preview_index=index), raw=True).read()
    assert still(0) != still(1)
    assert still(1) == still(1)


@pytest.mark.parametrize("index", [float("inf"), -1, "x", 1e308])
def test_a_strange_preview_index_falls_back_to_the_first_clip(index):
    from app.divein.api import DiveInService
    assert DiveInService._preview_start({"preview_index": index}, [10.0, 50.0]) == 10.0


def test_a_negative_file_number_is_not_served(server, media):
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    done = wait(server, post_json(server, "/api/divein/export", design(p, a, starts="0:02"))["id"])
    with pytest.raises(urllib.error.HTTPError) as caught:
        get(server, f"/api/divein/jobs/{done['id']}/files/-1")
    assert caught.value.code == 404


def test_start_times_are_kept_exact_not_rounded_to_the_second(server, media):
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    from app.divein.api import DiveInService
    svc = server.divein
    assert svc._starts({"starts": [10.6, "0:20.25"], "audio": a}) == [10.6, 20.25]


# ── listening to one clip ───────────────────────────────────────────────
def test_a_clips_sound_is_cut_on_the_server_for_listening(server, two_part_mix):
    """Browsers jump around big MP3s slowly and only roughly: the page plays an exact cut."""
    token = raw_upload(server, "audio", "mix.wav", two_part_mix)["token"]
    response = get(server, f"/api/divein/excerpt?audio={token}&start=8&seconds=4")
    assert response.headers["Content-Type"] == "audio/wav"
    import wave
    with wave.open(io.BytesIO(response.read())) as w:
        frames = np.frombuffer(w.readframes(w.getnframes()), np.int16).reshape(-1, 2)
        assert w.getframerate() == 44100 and w.getnframes() == 4 * 44100
    level = np.abs(frames[:, 0].astype(float))
    # 8-10s is the quiet part, 10-12s the loud one: the cut starts exactly at 8s.
    assert level[2 * 44100 + 2000:].mean() > 5 * level[:2 * 44100 - 2000].mean()


@pytest.mark.parametrize("query", ["start=-1&seconds=4", "start=x&seconds=4",
                                   "start=1&seconds=0", "start=1&seconds=500"])
def test_a_strange_excerpt_request_gets_a_plain_answer(server, two_part_mix, query):
    token = raw_upload(server, "audio", "mix.wav", two_part_mix)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        get(server, f"/api/divein/excerpt?audio={token}&{query}")
    assert caught.value.code == 400


# ── the redesigned page's needs ─────────────────────────────────────────
def test_an_uploaded_photo_can_be_fetched_back_for_the_page(server, media):
    """After a reload the page shows the photo again without asking for it."""
    _, photo = media
    token = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    response = get(server, f"/api/divein/photo?token={token}")
    assert response.headers["Content-Type"] == "image/jpeg"
    assert response.read() == photo


@pytest.mark.parametrize("token", ["", "nope.jpg", "../app.js", "..%2F..%2Frun"])
def test_only_uploaded_photos_can_be_fetched(server, token):
    with pytest.raises(urllib.error.HTTPError) as caught:
        get(server, f"/api/divein/photo?token={token}")
    assert caught.value.code in (400, 404)


def test_uploads_outlive_a_restart_of_the_app(tmp_path, monkeypatch):
    """The app's scratch folder is wiped on every start: a reload must still find the mix."""
    import os
    monkeypatch.setenv("HOME", str(tmp_path))       # never tidy the real caches from a test
    srv = create_server(host="127.0.0.1", port=0)
    try:
        uploads = srv.divein.uploads
        assert not uploads.startswith(srv.render_service.work_dir)
        assert uploads.startswith(os.path.expanduser("~/Library/Caches"))
    finally:
        srv.server_close()


def test_a_test_server_keeps_its_uploads_in_its_own_folder(server, tmp_path):
    assert server.divein.uploads.startswith(str(tmp_path))


def test_old_uploads_are_cleared_to_keep_the_folder_in_bounds(tmp_path):
    import os
    import time as clock
    from app.divein.api import tidy_uploads
    folder = tmp_path / "uploads"
    folder.mkdir()
    stale = folder / "stale.part"                # left by an app that was quit mid-upload
    stale.write_bytes(b"x" * 10)
    os.utime(stale, (clock.time() - 3 * 86400, clock.time() - 3 * 86400))
    (folder / "now.part").write_bytes(b"x" * 10)  # another copy of the app, uploading now
    for i, age in enumerate([300, 200, 100]):
        f = folder / f"{i}.mp3"
        f.write_bytes(b"x" * 1000)
        os.utime(f, (clock.time() - age, clock.time() - age))
    tidy_uploads(str(folder), max_bytes=2500)
    assert sorted(os.listdir(folder)) == ["1.mp3", "2.mp3", "now.part"]


def test_the_photo_in_use_counts_as_used_so_it_is_kept(server, media):
    """Tidying drops the longest-unused files first: the photo on screen mustn't be one."""
    import os
    import time as clock
    _, photo = media
    token = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    post_json(server, "/api/divein/still", design(token), raw=True).read()   # cached now
    path = os.path.join(server.divein.uploads, token)
    os.utime(path, (clock.time() - 86400, clock.time() - 86400))
    post_json(server, "/api/divein/still", design(token), raw=True).read()   # used again
    assert clock.time() - os.path.getmtime(path) < 60


def test_a_refused_upload_does_not_stay_on_disk(server):
    import os
    before = set(os.listdir(server.divein.uploads))
    with pytest.raises(urllib.error.HTTPError):
        raw_upload(server, "photo", "not-a-photo.jpg", b"this is not an image" * 100)
    assert set(os.listdir(server.divein.uploads)) == before


@pytest.fixture(scope="module")
def noisy_mp3(tmp_path_factory):
    """Noise never repeats, so a cut in the wrong place can't look right by chance."""
    path = tmp_path_factory.mktemp("noisy") / "mix.mp3"
    gv.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=d=20:c=pink:a=0.5",
            "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k", str(path)], "noise")
    return path.read_bytes()


def wav_frames(response):
    import wave
    with wave.open(io.BytesIO(response.read())) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).reshape(-1, 2).astype(int)


def wait_for_whole_sound(server, token, timeout=30):
    import time
    svc, deadline = server.divein, time.time() + timeout
    while svc.whole_sound(svc._resolve(token, "audio file")) is None:
        assert time.time() < deadline, "the whole mix was never decoded"
        time.sleep(0.05)


@pytest.mark.parametrize("start, seconds", [(0, 3), (3.217, 4), (11.5, 2.25), (18, 4)])
def test_cuts_from_the_once_decoded_mix_are_exactly_that_moment(server, noisy_mp3, start, seconds):
    """Clicking around while playing cuts from the mix decoded once: to the sample, silence past the end."""
    token = raw_upload(server, "audio", "mix.mp3", noisy_mp3)["token"]
    wait_for_whole_sound(server, token)
    got = wav_frames(get(server, f"/api/divein/excerpt?audio={token}&start={start}&seconds={seconds}"))
    import subprocess
    whole = np.frombuffer(subprocess.run(["ffmpeg", "-v", "error", "-i", server.divein._resolve(token, "audio file"),
                                          "-f", "s16le", "-ac", "2", "-ar", "44100", "-"],
                                         capture_output=True, check=True).stdout,
                          np.int16).reshape(-1, 2).astype(int)
    first, count = round(start * 44100), round(seconds * 44100)
    want = whole[first:first + count]
    want = np.concatenate([want, np.zeros((count - len(want), 2), int)])
    assert np.array_equal(got, want)


def test_the_once_decoded_mix_is_at_the_same_moment_as_cutting_it_fresh(server, noisy_mp3):
    """Cutting fresh garbles the first 1/20th of a second; after that the two are identical."""
    from app.divein.audio import decode_excerpt
    token = raw_upload(server, "audio", "mix.mp3", noisy_mp3)["token"]
    wait_for_whole_sound(server, token)
    got = wav_frames(get(server, f"/api/divein/excerpt?audio={token}&start=7.3&seconds=3"))
    fresh = decode_excerpt(server.divein._resolve(token, "audio file"), 7.3, 3, 44100)
    fresh = np.clip(np.round(fresh * 32767), -32768, 32767).astype(int)
    assert np.abs(got[4410:] - fresh[4410:]).max() <= 2


def test_cutting_from_the_once_decoded_mix_is_quick(server, noisy_mp3):
    import time
    token = raw_upload(server, "audio", "mix.mp3", noisy_mp3)["token"]
    wait_for_whole_sound(server, token)
    t = time.perf_counter()
    for start in (1, 2, 3, 4, 5):
        get(server, f"/api/divein/excerpt?audio={token}&start={start}.5&seconds=10").read()
    assert (time.perf_counter() - t) / 5 < 0.05


# ── 9:16 reels ───────────────────────────────────────────────────────────
def files_of(server, done):
    return {f["name"][-4:]: get(server, f["url"]).read() for f in done["files"]}


def test_a_photo_clip_can_be_a_9_by_16_reel(server, media, tmp_path):
    mix, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    a = raw_upload(server, "audio", "mix.mp3", mix)["token"]
    made = {}
    for aspect in ("4:5", "9:16"):
        done = wait(server, post_json(server, "/api/divein/export",
                                      design(p, a, starts="0:02", aspect=aspect))["id"])
        assert done["status"] == "done", done.get("error")
        made[aspect] = files_of(server, done)
    clip = tmp_path / "reel.mp4"
    clip.write_bytes(made["9:16"][".mp4"])
    import subprocess
    size = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=width,height", "-of", "csv=p=0", str(clip)],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert size == "1080,1920"


def test_the_page_can_show_a_reel_still(server, media):
    from PIL import Image
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    body = post_json(server, "/api/divein/still", design(p, aspect="9:16"), raw=True)
    assert Image.open(io.BytesIO(body.read())).size == (1080, 1920)
    layers = post_json(server, "/api/divein/layers", design(p, aspect="9:16"), raw=True)
    assert Image.open(io.BytesIO(layers.read())).size == (1080, 1920)


def test_an_unknown_shape_is_refused(server, media):
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        post_json(server, "/api/divein/still", design(p, aspect="21:9"), raw=True)
    assert caught.value.code == 400


def test_the_graphics_over_footage_come_without_the_photos_darkened_edges(server, media):
    """Footage has its own Dark edges switch; the page lays the graphics over it live."""
    from PIL import Image
    _, photo = media
    p = raw_upload(server, "photo", "dj.jpg", photo)["token"]
    edges = Image.open(io.BytesIO(post_json(server, "/api/divein/layers", design(p), raw=True).read()))
    bare = Image.open(io.BytesIO(post_json(server, "/api/divein/layers",
                                           design(p, footage=True), raw=True).read()))
    assert np.asarray(edges)[1340, 5, 3] > 50         # the photo's: dark in the corner
    assert np.asarray(bare)[1340, 5, 3] == 0          # the footage's: nothing there
    assert np.asarray(bare)[754, 540, 3] > 200        # but the tape is
