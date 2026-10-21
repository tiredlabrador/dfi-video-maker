"""
Tests for processing loose camera clips: no mix, each clip whole with its own sound.

The engine part: finding the real picture inside black bars, and cutting a
clip (or a stretch of it) with the look, keeping its own sound in sync.
"""
import subprocess

import numpy as np
import pytest

import generate_video as gv
from app.divein import footage_clip as fc
from app.divein.config import for_aspect, merge_config

FPS = 25
FLASH_FRAME = 100           # 4.0s in
SR = 48000


def make_video(path, picture, seconds=6, sound=None):
    """A test video from an ffmpeg picture recipe, with `sound` (mono floats at SR) if given."""
    command = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", picture]
    if sound is not None:
        wav = str(path) + ".f32"
        sound.astype(np.float32).tofile(wav)
        command += ["-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", wav,
                    "-c:a", "aac", "-shortest"]
    command += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "25",
                str(path)]
    gv.run(command, "test video")
    return path


def clip_of(tmp, name, filters, seconds=6, sound=None):
    """A video whose picture is `filters` applied to a moving test pattern."""
    picture = f"testsrc2=s=108x108:r={FPS}:d={seconds},{filters}" if filters else \
        f"testsrc2=s=108x192:r={FPS}:d={seconds}"
    return make_video(tmp / name, picture, seconds, sound)


# ── black bars ───────────────────────────────────────────────────────────
def test_a_picture_with_bars_above_and_below_is_found(tmp_path):
    video = clip_of(tmp_path, "letterbox.mp4", "pad=108:192:0:42:black")
    x, y, w, h = fc.picture_box(video)
    assert (x, w) == (0, 108)
    assert 42 <= y <= 46 and 100 <= h <= 108 and y + h <= 150


def test_a_picture_with_bars_at_the_sides_is_found(tmp_path):
    video = make_video(tmp_path / "pillar.mp4",
                       f"testsrc2=s=60x192:r={FPS}:d=4,pad=108:192:24:0:black", 4)
    x, y, w, h = fc.picture_box(video)
    assert (y, h) == (0, 192)
    assert 24 <= x <= 28 and 52 <= w <= 60 and x + w <= 84


def test_a_full_picture_has_no_bars(tmp_path):
    assert fc.picture_box(clip_of(tmp_path, "full.mp4", None)) is None


def test_a_dark_corner_fading_in_is_not_mistaken_for_a_bar(tmp_path):
    """A dark club: the top of the picture fades up from black, with no sharp edge."""
    video = make_video(tmp_path / "fade.mp4",
                       f"color=c=black:s=108x192:r={FPS}:d=3,geq=lum='min(255,Y*1.2)':cb=128:cr=128",
                       3)
    assert fc.picture_box(video) is None


def test_a_lamp_in_a_dark_room_is_not_mistaken_for_the_edge_of_a_bar(tmp_path):
    """Black above, with one small light in it: no straight edge across the picture."""
    video = make_video(tmp_path / "lamp.mp4",
                       f"color=c=black:s=108x192:r={FPS}:d=3,"
                       "drawbox=x=50:y=20:w=6:h=6:c=white:t=fill,"
                       "drawbox=x=0:y=120:w=108:h=72:c=0x606060:t=fill", 3)
    box = fc.picture_box(video)
    assert box is None or box[1] < 20


def test_bars_are_found_in_10_bit_hevc_with_compression_ripple(tmp_path):
    video = tmp_path / "hevc.mp4"
    gv.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", f"testsrc2=s=108x108:r={FPS}:d=3,pad=108:192:0:42:black",
            "-c:v", "libx265", "-x265-params", "log-level=error", "-crf", "32",
            "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1", str(video)], "hevc")
    x, y, w, h = fc.picture_box(video)
    assert 42 <= y <= 48 and 96 <= h <= 108 and y + h <= 152


def test_bars_are_found_in_a_clip_with_one_key_frame(tmp_path):
    video = tmp_path / "onekey.mp4"
    gv.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", f"testsrc2=s=108x108:r={FPS}:d=6,pad=108:192:0:42:black",
            "-c:v", "libx264", "-g", "250", "-pix_fmt", "yuv420p", str(video)], "one key frame")
    box = fc.picture_box(video)
    assert box is not None and 42 <= box[1] <= 46


def test_bars_are_found_in_a_very_short_clip(tmp_path):
    video = clip_of(tmp_path, "short.mp4", "pad=108:192:0:42:black", seconds=0.3)
    box = fc.picture_box(video)
    assert box is not None and 42 <= box[1] <= 46


def test_a_dark_picture_next_to_its_bar_is_kept(tmp_path):
    """Like the real Meet The Team clip: the picture's bottom is nearly black, but not pure black."""
    video = make_video(tmp_path / "darkedge.mp4",
                       f"testsrc2=s=108x108:r={FPS}:d=3,"
                       "drawbox=x=0:y=80:w=108:h=28:c=0x070707:t=fill,"
                       "pad=108:192:0:42:black", 3)
    x, y, w, h = fc.picture_box(video)
    assert y + h >= 146                             # the dark strip at the bottom stays in


def test_light_reaching_the_edge_late_in_the_clip_means_it_was_never_a_bar(tmp_path):
    """Black at the top for 17 of 20 seconds, then a light swings up there: it's the room."""
    video = make_video(tmp_path / "late.mp4",
                       f"testsrc2=s=108x150:r={FPS}:d=20,pad=108:192:0:42:black,"
                       f"drawbox=x=0:y=0:w=108:h=60:c=white:t=fill:enable='gte(t,17)'", 20)
    box = fc.picture_box(video)
    assert box is None or box[1] < 4


def test_long_clips_are_checked_without_reading_them_all(tmp_path, monkeypatch):
    """An hour-long file is 4GB: only a few moments of it are read."""
    video = clip_of(tmp_path, "letterbox.mp4", "pad=108:192:0:42:black", seconds=20)
    seen = []
    real = fc.subprocess.run

    def spy(command, *a, **kw):
        seen.append(command)
        return real(command, *a, **kw)
    monkeypatch.setattr(fc.subprocess, "run", spy)
    assert fc.picture_box(video) is not None
    reads = [c for c in seen if c[0] == "ffmpeg"]
    assert reads and all("-ss" in c and "-frames:v" in c for c in reads)


def test_an_unreadable_file_has_no_box_rather_than_an_error(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    assert fc.picture_box(bad) is None


# ── the clip with its own sound ──────────────────────────────────────────
def flash_and_click(path, fps=FPS):
    """(time of the brightest frame, time of the loudest moment) in a video file."""
    frames = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=8:10,format=gray",
                             "-f", "rawvideo", "pipe:1"], capture_output=True, check=True).stdout
    brightness = np.frombuffer(frames, np.uint8).reshape(-1, 80).mean(axis=1)
    sound = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "8000",
                            "-f", "f32le", "pipe:1"], capture_output=True, check=True).stdout
    sound = np.abs(np.frombuffer(sound, np.float32))
    return int(np.argmax(brightness)) / fps, int(np.argmax(sound)) / 8000


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True)
    return float(out.stdout)


def size(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True)
    return tuple(int(v) for v in out.stdout.strip().split(","))


@pytest.fixture(scope="module")
def flashing(tmp_path_factory):
    """6s of black with one white frame at 4.0s, and a click in its own sound at that instant."""
    tmp = tmp_path_factory.mktemp("flashing")
    rng = np.random.default_rng(3)
    sound = rng.normal(size=6 * SR) * 0.01
    at = int(FLASH_FRAME / FPS * SR)
    sound[at:at + 400] += rng.normal(size=400) * 0.8
    return make_video(tmp / "flash.mp4",
                      f"color=c=black:s=160x90:r={FPS}:d=6,"
                      f"drawbox=c=white:t=fill:enable='eq(n,{FLASH_FRAME})'", 6, sound)


CFG = for_aspect(merge_config({}), "9:16")


def own(video, out, start=0.0, seconds=None, **kw):
    seconds = seconds if seconds is not None else fc.clip_length(video) - start
    return fc.render(video, start, None, 0.0, 1.0, seconds, str(out), CFG, FPS, width=216, **kw)


def test_a_whole_clip_keeps_its_own_sound_in_sync(flashing, tmp_path):
    out = tmp_path / "out.mp4"
    assert own(flashing, out) is None             # nothing to measure against: it's its own sound
    flash, click = flash_and_click(out)
    assert flash == pytest.approx(4.0, abs=0.05)
    assert abs(flash - click) <= 1 / FPS
    assert duration(out) == pytest.approx(6.0, abs=0.1)


def test_a_stretch_from_the_middle_keeps_its_sound_in_sync(flashing, tmp_path):
    out = tmp_path / "out.mp4"
    own(flashing, out, start=2.5, seconds=3)
    flash, click = flash_and_click(out)
    assert flash == pytest.approx(1.5, abs=0.05)
    assert abs(flash - click) <= 1 / FPS
    assert duration(out) == pytest.approx(3.0, abs=0.1)


def test_the_look_keeps_its_own_sound_in_sync(flashing, tmp_path):
    from app.divein.footage_look import FootageLook
    out = tmp_path / "out.mp4"
    options = {"bw": True, "contrast": False, "grain": False, "vignette": False, "ghost": False}
    own(flashing, out, look=lambda w, h: FootageLook(CFG, "00.00", w, h, options))
    flash, click = flash_and_click(out)
    assert flash == pytest.approx(4.0, abs=0.05)
    assert abs(flash - click) <= 1 / FPS


def test_a_clip_with_no_sound_still_comes_out(tmp_path):
    video = clip_of(tmp_path, "silent.mp4", None, seconds=2)
    out = tmp_path / "out.mp4"
    own(video, out)
    assert size(out) == (216, 384)
    assert duration(out) == pytest.approx(2.0, abs=0.1)


def test_the_clip_length_is_read_from_the_file(flashing):
    assert fc.clip_length(flashing) == pytest.approx(6.0, abs=0.05)


def frame_at(path, w, h, at=1.0):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(at), "-i", str(path), "-frames:v", "1",
                          "-vf", f"scale={w}:{h},format=gray", "-f", "rawvideo", "pipe:1"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w).astype(float)


def test_bars_are_cut_off_and_a_blurred_copy_fills_the_frame(tmp_path):
    """A white square inside black bars, shown whole: above and below it, a dimmed blur of it."""
    video = make_video(tmp_path / "boxed.mp4",
                       f"color=c=white:s=108x108:r={FPS}:d=2,pad=108:192:0:42:black", 2)
    box = fc.picture_box(video)
    out = tmp_path / "out.mp4"
    own(video, out, box=box, zoom=0.1)              # as far out as it goes: the whole picture
    frame = frame_at(out, 108, 192)
    assert frame[96].mean() > 230                  # the square, across the middle
    assert 60 < frame[10].mean() < 200             # above: not black bars, the dimmed copy
    assert 60 < frame[182].mean() < 200


def test_filling_the_frame_uses_only_the_picture_not_the_bars(tmp_path):
    video = make_video(tmp_path / "boxed.mp4",
                       f"color=c=white:s=108x108:r={FPS}:d=2,pad=108:192:0:42:black", 2)
    out = tmp_path / "out.mp4"
    own(video, out, box=fc.picture_box(video), zoom=1.0)
    frame = frame_at(out, 108, 192)
    assert frame.min() > 200                       # no black anywhere


# ── the server: a folder of clips, no mix ────────────────────────────────
import json
import threading
import time
import urllib.error
import urllib.request

from app.server import create_server


@pytest.fixture
def server(tmp_path):
    srv = create_server(host="127.0.0.1", port=0, work_dir=str(tmp_path))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.base_url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield srv
    srv.shutdown()
    srv.server_close()


def call(server, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(server.base_url + path, data=data, method="POST" if data else "GET",
                                 headers={"Content-Type": "application/json"})
    try:
        response = urllib.request.urlopen(req, timeout=120)
        return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def finished(server, job_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        _, job = call(server, f"/api/divein/jobs/{job_id}")
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.2)
    raise AssertionError("job never finished")


@pytest.fixture(scope="module")
def folder(tmp_path_factory, flashing):
    """A folder of clips: the flash with its click, a letterboxed white square, and a silent one."""
    tmp = tmp_path_factory.mktemp("clips")
    (tmp / "A flash.mp4").write_bytes(flashing.read_bytes())
    make_video(tmp / "B boxed.mp4",
               f"color=c=white:s=108x108:r={FPS}:d=2,pad=108:192:0:42:black", 2)
    clip_of(tmp, "C silent.mov", None, seconds=2)
    (tmp / "notes.txt").write_text("not a video")
    return tmp


def read(server, folder, **kw):
    status, job = call(server, "/api/divein/clips", {"folder": str(folder), **kw})
    assert status == 202, job
    job = finished(server, job["id"])
    assert job["status"] == "done", job.get("error")
    return job["clips"]


def look(**on):
    return {"bw": False, "contrast": False, "grain": False, "vignette": False, "ghost": False, **on}


def clips_design(clips, **kw):
    d = {"clips": clips["token"], "aspect": "9:16", "overrides": {}, "glyph": "none",
         "graphics": {"logo": False, "tape": False, "name": False}, "footage_look": look()}
    d.update(kw)
    return d


def download(server, job, name_end, tmp_path):
    [f] = [f for f in job["files"] if f["name"].endswith(name_end)]
    out = tmp_path / f["name"]
    out.write_bytes(urllib.request.urlopen(server.base_url + f["url"], timeout=60).read())
    return out


def test_reading_a_folder_lists_its_clips_with_their_length_and_bars(server, folder):
    clips = read(server, folder)
    assert [c["name"] for c in clips["list"]] == ["A flash.mp4", "B boxed.mp4", "C silent.mov"]
    flash, boxed, silent = clips["list"]
    assert flash["duration"] == pytest.approx(6.0, abs=0.1)
    assert (flash["width"], flash["height"]) == (160, 90)
    assert flash["box"] is None and boxed["box"] is not None
    assert flash["sound"] and not silent["sound"]


def test_only_the_clips_dropped_are_read_when_names_are_given(server, folder):
    clips = read(server, folder, names=["C silent.mov", "A flash.mp4"])
    assert [c["name"] for c in clips["list"]] == ["A flash.mp4", "C silent.mov"]


def test_a_folder_with_no_videos_says_so(server, tmp_path):
    status, body = call(server, "/api/divein/clips", {"folder": str(tmp_path)})
    assert status == 400 and "no videos" in body["error"].lower()


def test_each_clip_exports_whole_with_its_own_sound_in_sync(server, folder, tmp_path):
    clips = read(server, folder)
    status, job = call(server, "/api/divein/export", clips_design(clips))
    assert status == 202, job
    job = finished(server, job["id"])
    assert job["status"] == "done", job.get("error")
    assert sorted(f["name"] for f in job["files"]) == ["A flash.mp4", "B boxed.mp4",
                                                       "C silent.mp4"]
    out = download(server, job, "A flash.mp4", tmp_path)
    assert size(out) == (1080, 1920)
    assert duration(out) == pytest.approx(6.0, abs=0.1)
    flash, click = flash_and_click(out)
    assert flash == pytest.approx(4.0, abs=0.05) and abs(flash - click) <= 1 / FPS
    assert job["zip_url"]


def test_only_the_chosen_clips_are_exported(server, folder):
    clips = read(server, folder)
    _, job = call(server, "/api/divein/export", clips_design(clips, include=[1]))
    job = finished(server, job["id"])
    assert [f["name"] for f in job["files"]] == ["B boxed.mp4"]


def test_bars_are_left_out_of_the_export(server, folder, tmp_path):
    clips = read(server, folder, names=["B boxed.mp4"])
    _, job = call(server, "/api/divein/export",
                  clips_design(clips, footage_crops=[{"cx": 0.5, "cy": 0.5, "zoom": 1}]))
    job = finished(server, job["id"])
    assert job["status"] == "done", job.get("error")
    assert frame_at(download(server, job, ".mp4", tmp_path), 108, 192).min() > 200


def test_the_preview_is_a_short_small_bit_of_the_chosen_clip_from_where_asked(server, folder,
                                                                             tmp_path):
    clips = read(server, folder)
    _, job = call(server, "/api/divein/preview",
                  clips_design(clips, preview_index=0, preview_from=3.0,
                               overrides={"export": {"preview_seconds": 2}}))
    job = finished(server, job["id"])
    assert job["status"] == "done", job.get("error")
    [f] = job["files"]
    out = download(server, job, f["name"][-12:], tmp_path)
    assert size(out)[0] < 1080
    assert duration(out) == pytest.approx(2.0, abs=0.1)
    flash, click = flash_and_click(out)
    assert flash == pytest.approx(1.0, abs=0.05) and abs(flash - click) <= 1 / FPS


def test_the_preview_near_the_end_shows_the_last_seconds(server, folder, tmp_path):
    clips = read(server, folder)
    _, job = call(server, "/api/divein/preview",
                  clips_design(clips, preview_index=0, preview_from=5.5,
                               overrides={"export": {"preview_seconds": 2}}))
    job = finished(server, job["id"])
    out = download(server, job, job["files"][0]["name"][-12:], tmp_path)
    assert duration(out) == pytest.approx(2.0, abs=0.1)


def test_the_ghost_and_graphics_work_on_clips_including_silent_ones(server, folder):
    clips = read(server, folder)
    _, job = call(server, "/api/divein/export",
                  clips_design(clips, footage_look=look(ghost=True, bw=True),
                               graphics={"logo": True, "tape": False, "name": False}))
    job = finished(server, job["id"])
    assert job["status"] == "done", job.get("error")
    assert len(job["files"]) == 3


def test_clips_that_have_not_been_read_are_refused_plainly(server):
    status, body = call(server, "/api/divein/export", {"clips": "nope", "overrides": {}})
    assert status == 400 and "clips" in body["error"].lower()


def test_neither_a_mix_nor_clips_is_refused_plainly(server):
    status, body = call(server, "/api/divein/export", {"overrides": {}})
    assert status == 400 and "footage" in body["error"].lower()


def test_the_page_can_play_a_clip_by_number(server, folder):
    clips = read(server, folder)
    req = urllib.request.Request(f"{server.base_url}/api/divein/footage/video?clips="
                                 f"{clips['token']}&video=1")
    body = urllib.request.urlopen(req, timeout=30).read()
    assert body == (folder / "B boxed.mp4").read_bytes()


def thumb(server, clips, i):
    req = urllib.request.Request(f"{server.base_url}/api/divein/clips/thumb?clips="
                                 f"{clips['token']}&video={i}")
    response = urllib.request.urlopen(req, timeout=30)
    return response.headers["Content-Type"], response.read()


def test_each_clip_has_a_small_thumbnail(server, folder, tmp_path):
    clips = read(server, folder)
    kind, body = thumb(server, clips, 0)
    assert kind == "image/jpeg" and body[:2] == b"\xff\xd8"
    (tmp_path / "t.jpg").write_bytes(body)
    w, h = size(tmp_path / "t.jpg")
    assert h <= 200 and w <= 360


def test_a_thumbnail_leaves_out_the_black_bars(server, folder, tmp_path):
    clips = read(server, folder, names=["B boxed.mp4"])
    _, body = thumb(server, clips, 0)
    (tmp_path / "t.jpg").write_bytes(body)
    w, h = size(tmp_path / "t.jpg")
    assert abs(w / h - 1) < 0.06                        # the white square, not the 9:16 frame
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(tmp_path / "t.jpg"), "-f", "rawvideo",
                          "-pix_fmt", "gray", "pipe:1"], capture_output=True, check=True).stdout
    assert np.frombuffer(raw, np.uint8).min() > 180


def test_a_thumbnail_of_an_unknown_clip_is_not_found(server, folder):
    clips = read(server, folder)
    with pytest.raises(urllib.error.HTTPError) as caught:
        thumb(server, clips, 9)
    assert caught.value.code == 404


# ── from the server review ───────────────────────────────────────────────
@pytest.fixture
def same_names(tmp_path, flashing):
    """Two clips whose names differ only in capitals: one file each on a Mac's disk."""
    folder = tmp_path / "same"
    folder.mkdir()
    (folder / "Clip.mp4").write_bytes(flashing.read_bytes())
    clip_of(folder, "clip.mov", None, seconds=2)
    return folder


def test_clips_named_alike_but_for_capitals_both_export(server, same_names, tmp_path):
    clips = read(server, same_names)
    if len(clips["list"]) < 2:
        pytest.skip("this disk tells capitals apart, so the two files are one")
    _, job = call(server, "/api/divein/export", clips_design(clips))
    job = finished(server, job["id"])
    assert job["status"] == "done", job.get("error")
    names = [f["name"] for f in job["files"]]
    assert len({n.lower() for n in names}) == 2, names
    lengths = sorted(round(duration(download(server, job, n, tmp_path)), 1) for n in names)
    assert lengths == [2.0, 6.0]


def test_a_clips_export_downloads_as_clips_zip(server, folder):
    clips = read(server, folder)
    _, job = call(server, "/api/divein/export", clips_design(clips))
    job = finished(server, job["id"])
    response = urllib.request.urlopen(server.base_url + job["zip_url"], timeout=60)
    assert 'filename="Clips.zip"' in response.headers["Content-Disposition"] \
        or "Clips.zip" in response.headers["Content-Disposition"]


@pytest.mark.parametrize("field", ["preview_from", "zoom", "brightness"])
def test_absurdly_big_numbers_are_kept_in_bounds_not_a_crash(server, folder, field):
    clips = read(server, folder)
    big = 10 ** 400
    extra = {"preview_from": {"preview_from": big},
             "zoom": {"footage_crops": [{"cx": big, "cy": 0.5, "zoom": big}]},
             "brightness": {"footage_look": {**look(), "brightness": big}}}[field]
    status, job = call(server, "/api/divein/preview",
                       clips_design(clips, preview_index=0,
                                    overrides={"export": {"preview_seconds": 1}}, **extra))
    assert status == 202, job
    assert finished(server, job["id"])["status"] == "done"


def test_dropped_files_with_accents_are_found_however_the_name_is_spelt(server, tmp_path, flashing):
    import unicodedata
    folder = tmp_path / "accents"
    folder.mkdir()
    decomposed = unicodedata.normalize("NFD", "Café.mp4")
    (folder / decomposed).write_bytes(flashing.read_bytes())
    clips = read(server, folder, names=[unicodedata.normalize("NFC", "Café.mp4")])
    assert len(clips["list"]) == 1


def test_a_clip_whose_sound_stops_early_still_previews_with_the_ghost(server, tmp_path):
    folder = tmp_path / "short sound"
    folder.mkdir()
    sound = (np.random.default_rng(1).normal(size=SR) * 0.1).astype(np.float32)
    sound.tofile(tmp_path / "s.f32")                               # 1s of sound, 4s of picture
    gv.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=108x192:r={FPS}:d=4",
            "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", str(tmp_path / "s.f32"),
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(folder / "a.mp4")],
           "short sound")
    clips = read(server, folder)
    _, job = call(server, "/api/divein/preview",
                  clips_design(clips, preview_index=0, preview_from=3.0,
                               footage_look=look(ghost=True),
                               overrides={"export": {"preview_seconds": 1}}))
    job = finished(server, job["id"])
    assert job["status"] == "done", job.get("error")


def test_a_long_clip_finds_its_beats_from_a_smaller_copy_of_its_sound(server, folder, monkeypatch):
    from app.divein import api
    monkeypatch.setattr(api, "LONG_CLIP", 1.0)          # every clip counts as long
    clips = read(server, folder, names=["A flash.mp4"])
    _, job = call(server, "/api/divein/export",
                  clips_design(clips, footage_look=look(ghost=True), glyph="rings"))
    job = finished(server, job["id"])
    assert job["status"] == "done", job.get("error")
