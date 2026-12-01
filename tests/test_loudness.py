"""
Tests for evening out volume: each clip is turned up or down as a whole, so a
quiet master doesn't sound quiet next to a loud one. Never squashed: no
compression, and never turned up so far that its peaks would distort.
"""
import pytest

import generate_video as gv


def tone(path, volume, seconds=6):
    gv.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi",
            "-i", f"sine=frequency=1000:duration={seconds}", "-af", f"volume={volume}dB",
            "-ac", "2", "-ar", "44100", str(path)], "tone")
    return str(path)


@pytest.mark.parametrize("volume", [-4, 8])
def test_quiet_and_loud_clips_come_out_the_same(tmp_path, volume):
    path = tone(tmp_path / "a.wav", volume)
    gain = gv.clip_gain(path, 0, 5, -20)
    assert abs(gv.measure_loudness(path, 0, 5)[0] + gain + 20) < 0.1


def test_a_clip_is_never_turned_up_past_its_peaks(tmp_path):
    path = tone(tmp_path / "a.wav", 12)
    loudness, peak = gv.measure_loudness(path, 0, 5)
    gain = gv.clip_gain(path, 0, 5, 0)             # absurdly loud
    assert gain == pytest.approx(gv.PEAK_LIMIT_DB - peak, abs=0.05)


def test_a_clip_whose_peaks_are_already_high_is_not_turned_down_for_it(tmp_path):
    """The limit only stops it being turned up; a quiet, spiky clip is left as it is."""
    path = tone(tmp_path / "a.wav", 21)            # peaks above the limit
    assert gv.clip_gain(path, 0, 5, 20) == 0


def test_silence_and_unreadable_sound_are_left_alone(tmp_path):
    path = tmp_path / "s.wav"
    gv.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i",
            "anullsrc=d=5", str(path)], "silence")
    assert gv.clip_gain(str(path), 0, 5, -14) == 0
    (tmp_path / "x.wav").write_bytes(b"no")
    assert gv.clip_gain(str(tmp_path / "x.wav"), 0, 5, -14) == 0


def test_it_is_measured_where_the_clip_is_not_over_the_whole_track(tmp_path):
    loud, quiet = tone(tmp_path / "l.wav", 10), tone(tmp_path / "q.wav", -10)
    both = tmp_path / "both.wav"
    gv.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", loud, "-i", quiet, "-filter_complex",
            "concat=n=2:v=0:a=1", str(both)], "join")
    assert gv.clip_gain(str(both), 6.5, 5, -20) - gv.clip_gain(str(both), 0, 5, -20) > 15


def test_the_video_carries_it_and_only_when_asked(tmp_path):
    from PIL import Image
    art = tmp_path / "a.png"
    Image.new("RGB", (60, 60), "red").save(art)
    path = tone(tmp_path / "a.wav", 6)
    size = dict(canvas_w=108, canvas_h=134, circle_diameter=80, hole_diameter=4,
                clip_length_seconds=4, caption=False)
    levels = []
    for target in (None, -20):
        out = str(tmp_path / f"{target}.mp4")
        gv.render_video(path, str(art), 0, out, gv.RenderConfig(loudness_target=target, **size))
        levels.append(gv.measure_loudness(out, 0, 4)[0])
    assert abs(levels[1] + 20) < 0.5
    assert abs(levels[0] - gv.measure_loudness(path, 0, 4)[0]) < 0.5
