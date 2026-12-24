"""Rendered videos, measured with the real FFmpeg."""

import math
import os
import re
import signal
import subprocess
import sys
import time

import numpy as np
import pytest
import soundfile as sf

from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from video import (
    CAPTION_PRESETS,
    CaptionStyle,
    RenderError,
    Scene,
    Word,
    extract_thumbnail,
    render_short,
)
from video import audio, camera, ffmpeg, fonts, render

FONT = os.path.join(ROOT_DIR, "fonts", "bold_font.ttf")
RATE = 24000
SMALL = (270, 480)
WORDS = [Word(0.1, 0.5, " Hello"), Word(0.5, 0.9, " small"), Word(0.9, 1.4, " world")]


@pytest.fixture(autouse=True)
def configured_font(monkeypatch):
    """The tests do not depend on the config.json of the user."""
    monkeypatch.setattr(fonts, "get_font", lambda: "bold_font.ttf")


@pytest.fixture
def small(monkeypatch):
    """A small video is rendered much faster."""
    monkeypatch.setattr(render, "SIZE", SMALL)


def _write_voice(path, seconds: float, volume: float = 0.2) -> str:
    """Something like speech: syllables of different loudness with pauses."""
    t = np.arange(round(seconds * RATE)) / RATE
    tone = sum(np.sin(2 * np.pi * 140 * n * t) / n for n in range(1, 12))
    syllables = np.clip(np.sin(2 * np.pi * 3 * t), 0, 1) * (0.6 + 0.4 * np.sin(2 * t))
    sf.write(path, np.clip(volume * tone * syllables, -1, 1), RATE)
    return str(path)


def _write_music(path, seconds: float, volume: float = 0.8) -> str:
    t = np.arange(round(seconds * 44100)) / 44100
    wave = volume * np.sin(2 * np.pi * 440 * t)
    sf.write(path, np.stack([wave, wave], axis=1), 44100)
    return str(path)


def _write_image(path, size=(90, 160), color=(200, 30, 30)) -> str:
    Image.new("RGB", size, color).save(path)
    return str(path)


def _run(*arguments) -> subprocess.CompletedProcess:
    return subprocess.run(
        [ffmpeg.get_ffmpeg(), "-hide_banner", "-nostdin", *arguments], capture_output=True
    )


def _describe(path) -> str:
    """What FFmpeg says about a file."""
    return _run("-i", path).stderr.decode("utf-8", "replace")


def _read_frames(path, size) -> np.ndarray:
    raw = _run("-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "rgb24", "-").stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, size[1], size[0], 3)


def _read_sound(path) -> np.ndarray:
    raw = _run("-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", "48000", "-").stdout
    return np.frombuffer(raw, np.float32)


def _measure(path) -> tuple[float, float]:
    """Integrated loudness and true peak."""
    log = _run("-i", path, "-vn", "-af", "ebur128=peak=true", "-f", "null", "-").stderr.decode()
    summary = log[log.rindex("Summary:") :]
    return (
        float(re.search(r"I:\s+(-?[\d.]+) LUFS", summary).group(1)),
        float(re.search(r"Peak:\s+(-?[\d.]+) dBFS", summary).group(1)),
    )


def _level(sound: np.ndarray) -> float:
    return 20 * math.log10(max(float(np.sqrt(np.mean(sound**2))), 1e-9))


# --- The finished file -------------------------------------------------------------------


def test_full_size_video(tmp_path):
    voice = _write_voice(tmp_path / "voice.wav", 1.51)
    scenes = [
        Scene(_write_image(tmp_path / "a.png", (320, 180)), 0, 0.7),
        Scene(_write_image(tmp_path / "b.png", (90, 400), (20, 20, 200)), 0.7, 1.5),
    ]
    fractions = []
    output = tmp_path / "new folder" / "short.mp4"

    result = render_short(
        scenes, voice, WORDS, str(output), _write_music(tmp_path / "music.wav", 0.5),
        CAPTION_PRESETS["karaoke"], on_progress=fractions.append,
    )

    assert result == str(output)
    assert os.listdir(output.parent) == ["short.mp4"]
    description = _describe(result)
    assert "h264 (High)" in description and "1080x1920" in description
    assert "yuv420p(tv, bt709" in description and "30 fps" in description
    assert re.search(r"Audio: aac.*48000 Hz, stereo", description)
    hours, minutes, seconds = re.search(r"Duration: (\d+):(\d+):([\d.]+)", description).groups()
    assert (hours, minutes) == ("00", "00")
    # Half a frame at most
    assert float(seconds) == pytest.approx(1.51, abs=1 / 30)

    # Players can start before everything is loaded
    content = output.read_bytes()
    assert content.index(b"moov") < content.index(b"mdat")

    assert fractions == sorted(fractions)
    assert fractions[0] == 0 and fractions[-1] == 1
    assert any(0.1 < fraction < 1 for fraction in fractions)


@pytest.mark.parametrize("libass", [True, False])
@pytest.mark.parametrize("preset", CAPTION_PRESETS)
def test_captions_are_visible_while_words_are_spoken(tmp_path, small, monkeypatch, preset, libass):
    if libass and not ffmpeg.has_filter("ass"):
        pytest.skip("FFmpeg was built without libass")
    monkeypatch.setattr(render, "has_filter", lambda name: libass)
    style = CAPTION_PRESETS[preset]
    voice = _write_voice(tmp_path / "voice.wav", 2.5)
    # Gray, so that every color comes from the captions
    scene = Scene(_write_image(tmp_path / "a.png", color=(120, 120, 120)), 0, 2.5)
    words = [Word(0.5, 0.9, " Hello"), Word(0.9, 1.3, " world")]

    path = render_short([scene], voice, words, str(tmp_path / "out.mp4"), None, style)
    frames = _read_frames(path, SMALL).astype(int)

    assert len(frames) == 75
    different = np.abs(frames - 120).max(axis=3) > 60
    assert not different[:14].any()
    assert different[20].any() and different[35].any()
    assert not different[52:].any()

    rows, columns = np.where(different[20:38].any(axis=0))
    assert rows.max() < 0.8 * SMALL[1] and rows.min() > 0.4 * SMALL[1]
    assert columns.min() > 20 and columns.max() < SMALL[0] - 25

    # The color of the spoken word (or its box) moves from the left to the right word
    color = [int((style.box or style.highlight)[i : i + 2], 16) for i in (1, 3, 5)]

    def find_highlight(frame: int) -> float:
        distance = np.abs(frames[frame] - color).max(axis=2)
        _, x = np.where(distance < 45)
        assert len(x) > 20
        return x.mean()

    assert find_highlight(24) < SMALL[0] / 2 - 15
    assert find_highlight(36) > SMALL[0] / 2 + 5


def test_both_ways_to_draw_captions_look_the_same(tmp_path, monkeypatch):
    if not ffmpeg.has_filter("ass"):
        pytest.skip("FFmpeg was built without libass")
    voice = _write_voice(tmp_path / "voice.wav", 0.9)
    scene = Scene(_write_image(tmp_path / "a.png", color=(60, 120, 90)), 0, 1)
    pictures = []
    for libass in (True, False):
        monkeypatch.setattr(render, "has_filter", lambda name, libass=libass: libass)
        path = render_short(
            [scene], voice, [Word(0, 0.5, " Quick"), Word(0.5, 0.9, " fox")],
            str(tmp_path / f"{libass}.mp4"),
        )
        extract_thumbnail(path, str(tmp_path / f"{libass}.png"), 0.4)
        with Image.open(tmp_path / f"{libass}.png") as image:
            pictures.append(np.asarray(image.convert("RGB")).astype(int))

    different = np.abs(pictures[0] - pictures[1]).max(axis=2) > 80
    captions = np.abs(pictures[0] - (60, 120, 90)).max(axis=2) > 80
    # Only the edges of the letters differ
    assert captions.sum() > 10000
    assert different.sum() < 0.06 * captions.sum()


def test_right_to_left_captions_do_not_use_libass(monkeypatch):
    from video.captions import get_phrases

    monkeypatch.setattr(render, "has_filter", lambda name: True)
    arabic = get_phrases([Word(0, 1, "مرحبا")], CaptionStyle(font=FONT), SMALL, 2)
    english = get_phrases([Word(0, 1, "hello")], CaptionStyle(font=FONT), SMALL, 2)
    monkeypatch.setattr(render.features, "check", lambda name: True)
    assert render._can_use_libass(english)
    assert not render._can_use_libass(arabic)
    # Without raqm, only libass can join the letters
    monkeypatch.setattr(render.features, "check", lambda name: False)
    assert render._can_use_libass(arabic)


# --- Images ------------------------------------------------------------------------------


@pytest.mark.parametrize("size", [(90, 160), (400, 100), (50, 500), (7, 5), (1, 1), (3000, 2000)])
def test_every_shape_fills_the_screen(tmp_path, small, size):
    voice = _write_voice(tmp_path / "voice.wav", 0.4)
    image = _write_image(tmp_path / "a.png", size, (220, 40, 40))
    path = render_short([Scene(image, 0, 1)], voice, [], str(tmp_path / "out.mp4"))

    frames = _read_frames(path, SMALL).astype(int)
    assert len(frames) == 12
    assert np.abs(frames - (220, 40, 40)).max() < 12


def test_scenes_follow_each_other_with_short_crossfades(tmp_path, small):
    voice = _write_voice(tmp_path / "voice.wav", 3.0)
    red, green, blue = [
        _write_image(tmp_path / f"{i}.png", color=color)
        for i, color in enumerate([(200, 0, 0), (0, 200, 0), (0, 0, 200)])
    ]
    # Not in order, with a gap after the first one, and shorter than the voice
    scenes = [Scene(blue, 2.0, 2.5), Scene(red, 0.0, 0.8), Scene(green, 1.0, 2.0)]
    path = render_short(scenes, voice, [], str(tmp_path / "out.mp4"))

    frames = _read_frames(path, SMALL).astype(int)
    colors = frames.mean(axis=(1, 2))
    assert len(frames) == 90
    assert [int(np.argmax(colors[i])) for i in (0, 24, 31, 45, 58, 61, 89)] == [0, 0, 1, 1, 1, 2, 2]
    for cut in (30, 60):
        # Mixed at the cut, clean right before and after the crossfade
        assert np.sort(colors[cut])[1] > 50
        assert np.sort(colors[cut - 6])[1] < 15 and np.sort(colors[cut + 5])[1] < 15


def test_very_short_scenes_are_cut_instead(tmp_path, small):
    voice = _write_voice(tmp_path / "voice.wav", 1.0)
    images = [
        _write_image(tmp_path / f"{i}.png", color=(250, 0, 0) if i % 2 else (0, 0, 250))
        for i in range(12)
    ]
    scenes = [Scene(image, i / 12, (i + 1) / 12) for i, image in enumerate(images)]
    path = render_short(scenes, voice, [], str(tmp_path / "out.mp4"))
    colors = _read_frames(path, SMALL).mean(axis=(1, 2))
    assert len(colors) == 30
    assert all(np.sort(color)[1] < 25 for color in colors)


def test_unreadable_images_are_skipped(tmp_path, small, capsys):
    voice = _write_voice(tmp_path / "voice.wav", 1.0)
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    good = _write_image(tmp_path / "good.png", color=(0, 200, 0))
    output = str(tmp_path / "out.mp4")

    path = render_short([Scene(str(broken), 0, 0.5), Scene(good, 0.5, 1)], voice, [], output)
    assert _read_frames(path, SMALL)[0].mean(axis=(0, 1))[1] > 150
    assert "Skipping unreadable image" in capsys.readouterr().out

    os.remove(path)
    for scenes in ([], [Scene(str(broken), 0, 1)], [Scene(str(tmp_path / "no.png"), 0, 1)]):
        with pytest.raises(RenderError, match="no images"):
            render_short(scenes, voice, [], output)
    assert not os.path.exists(output)


def test_transparent_and_rotated_images(tmp_path):
    transparent = Image.new("RGBA", (90, 160), (255, 255, 255, 0))
    transparent.save(tmp_path / "a.png")
    brightness = np.asarray(camera.load_image(str(tmp_path / "a.png"), SMALL)[0])
    assert brightness.max() < 40

    # Stored sideways, like the photos of many phones
    photo = Image.new("RGB", (160, 90))
    exif = photo.getexif()
    exif[0x0112] = 6
    photo.save(tmp_path / "b.jpg", exif=exif)
    planes = camera.load_image(str(tmp_path / "b.jpg"), SMALL)
    assert planes[0].size == (90, 160)


# --- Camera ------------------------------------------------------------------------------


@pytest.mark.parametrize("index", range(len(camera.MOVES)))
@pytest.mark.parametrize("frames", [1, 2, 40, 105, 900])
def test_camera_moves_slowly_and_never_leaves_the_image(index, frames):
    windows = np.array([camera.get_window(index, i, frames, 30) for i in range(frames)])
    assert windows.min() >= 0 and windows.max() <= 1
    # Same scale in both directions
    assert windows[:, 2] - windows[:, 0] == pytest.approx(windows[:, 3] - windows[:, 1])

    if frames > 2:
        steps = np.abs(np.diff(windows, axis=0)) * 1080
        assert steps.max() < 2.5
        # No sudden changes of the speed
        assert np.abs(np.diff(windows, 2, axis=0)).max() * 1080 < 0.05
        assert steps.max(axis=1).sum() > 10


def test_neighbouring_scenes_move_differently():
    directions = []
    for start, end in camera.MOVES:
        directions.append(tuple(np.sign(np.subtract(end, start)).round()))
    for before, after in zip(directions, [*directions[1:], directions[0]], strict=True):
        assert before != after


def test_camera_moves_between_pixels():
    """The jitter of zoompan is a movement of 0 or 1 pixel instead of a part of it."""
    ramp = Image.fromarray(np.tile(np.linspace(0, 255, 270).astype(np.uint8), (480, 1)))
    shot = camera.Shot((ramp, ramp.resize((135, 240)), ramp.resize((135, 240))), 0, 90)
    # The second move is a pan with a constant speed
    still = camera.Shot(shot.planes, 0, 0)
    frames = list(camera.draw_frames([still, shot], SMALL, 30, 2))
    middle = [
        np.frombuffer(frame, np.uint8)[: 270 * 480].reshape(480, 270)[:, 100:170].mean()
        for frame in frames
    ]
    steps = np.diff(middle)
    assert len(frames) == 90
    assert steps.mean() > 0.05
    assert steps.std() < 0.25 * steps.mean()


def test_get_scene_frames():
    assert camera.get_scene_frames([0, 1, 2], 3.0, 30) == [(0, 30), (30, 60), (60, 90)]
    # The first one starts immediately, scenes after the end get no frames
    assert camera.get_scene_frames([0.5, 1, 9], 2.01, 30) == [(0, 30), (30, 61), (61, 61)]
    # Exactly representable durations do not get an additional frame
    assert camera.get_scene_frames([0], 0.1 * 3, 30) == [(0, 9)]


# --- Sound -------------------------------------------------------------------------------


@pytest.mark.parametrize("volume", [0.004, 0.2, 5.0])
def test_the_voice_always_has_the_same_loudness(tmp_path, small, volume):
    voice = _write_voice(tmp_path / "voice.wav", 6.0, volume)
    music = _write_music(tmp_path / "music.wav", 2.0)
    scene = Scene(_write_image(tmp_path / "a.png"), 0, 6)
    path = render_short([scene], voice, [], str(tmp_path / "out.mp4"), music)

    loudness, peak = _measure(path)
    assert loudness == pytest.approx(-14, abs=1)
    assert peak < -0.5


def test_music_is_looped_ducked_and_faded_out(tmp_path, small, monkeypatch):
    # Two seconds of voice, three of silence, two of voice, two of silence
    parts = []
    for index, seconds in enumerate((2, 2)):
        path = _write_voice(tmp_path / f"{index}.wav", seconds)
        parts += [sf.read(path)[0], np.zeros((3 - index) * RATE)]
    voice = str(tmp_path / "voice.wav")
    sf.write(voice, np.concatenate(parts), RATE)
    # Shorter than the pause, so the pause is only filled if it is looped
    music = _write_music(tmp_path / "music.wav", 0.7)
    scene = Scene(_write_image(tmp_path / "a.png"), 0, 9)

    path = render_short([scene], voice, [], str(tmp_path / "out.mp4"), music)
    sound = _read_sound(path)
    assert len(sound) / 48000 == pytest.approx(9.0, abs=0.05)

    def music_level(start: float, end: float) -> float:
        """Level of the music, which is the only sound at exactly 440 Hz."""
        part = sound[round(start * 48000) : round(end * 48000)]
        t = np.arange(len(part)) / 48000
        return 20 * math.log10(abs(np.mean(part * np.exp(-2j * np.pi * 440 * t))) + 1e-9)

    in_the_pause = music_level(3.5, 4.5)
    assert in_the_pause > -45
    assert music_level(0.8, 1.8) < in_the_pause - 4
    # Everything is faded out at the end
    assert _level(sound[-2400:]) < in_the_pause - 15


def test_without_usable_music_there_is_only_the_voice(tmp_path, small, capsys):
    voice = _write_voice(tmp_path / "voice.wav", 1.0)
    broken = tmp_path / "song.mp3"
    broken.write_bytes(b"not a song")
    scene = Scene(_write_image(tmp_path / "a.png"), 0, 1)
    path = render_short([scene], voice, [], str(tmp_path / "out.mp4"), str(broken))
    assert os.path.isfile(path)
    assert "Continuing without music" in capsys.readouterr().out


@pytest.mark.parametrize("seconds", [0.05, 0.3])
def test_very_short_or_silent_voice(tmp_path, small, seconds):
    voice = str(tmp_path / "voice.wav")
    sf.write(voice, np.zeros(round(seconds * RATE)), RATE)
    scene = Scene(_write_image(tmp_path / "a.png"), 0, 1)
    music = _write_music(tmp_path / "music.wav", 2.0)
    path = render_short([scene], voice, WORDS, str(tmp_path / "out.mp4"), music)
    assert len(_read_frames(path, SMALL)) == math.ceil(round(seconds * 30, 3))


def test_measure_audio_finds_the_exact_duration(tmp_path):
    _, duration = audio.measure_audio(_write_voice(tmp_path / "a.wav", 1.234), audio.FORMAT)
    assert duration == pytest.approx(1.234, abs=0.001)


# --- Errors ------------------------------------------------------------------------------


def test_errors_name_the_reason(tmp_path, small):
    scene = Scene(_write_image(tmp_path / "a.png"), 0, 1)
    output = str(tmp_path / "out.mp4")
    with pytest.raises(RenderError, match="No such file") as error:
        render_short([scene], str(tmp_path / "missing.wav"), [], output)
    assert " @ 0x" not in str(error.value)

    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"not a sound" * 100)
    with pytest.raises(RenderError, match="broken.wav"):
        render_short([scene], str(broken), [], output)
    assert not os.path.exists(output)


def test_a_failure_while_rendering_keeps_the_old_video(tmp_path, small, monkeypatch):
    voice = _write_voice(tmp_path / "voice.wav", 1.0)
    scene = Scene(_write_image(tmp_path / "a.png"), 0, 1)
    output = tmp_path / "out.mp4"
    output.write_bytes(b"old video")
    monkeypatch.setattr(render, "get_audio_graph", lambda *args: "[1:a]nosuchfilter[audio]")

    with pytest.raises(RenderError, match="nosuchfilter"):
        render_short([scene], voice, [], str(output))
    assert output.read_bytes() == b"old video"
    assert not list(tmp_path.glob("*.part*"))


def test_a_failing_camera_is_reported(tmp_path, small, monkeypatch):
    voice = _write_voice(tmp_path / "voice.wav", 1.0)
    scene = Scene(_write_image(tmp_path / "a.png"), 0, 1)

    def fail(*args):
        raise MemoryError("out of memory")

    monkeypatch.setattr(camera, "_cut_out", fail)
    with pytest.raises(RenderError, match="out of memory"):
        render_short([scene], voice, [], str(tmp_path / "out.mp4"))
    assert sorted(path.name for path in tmp_path.iterdir()) == ["a.png", "voice.wav"]


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, ValueError])
def test_an_interruption_stops_ffmpeg_and_removes_the_file(
    tmp_path, small, monkeypatch, interruption
):
    voice = _write_voice(tmp_path / "voice.wav", 60.0)
    scene = Scene(_write_image(tmp_path / "a.png"), 0, 60)
    processes = []
    popen = subprocess.Popen

    def remember(*args, **options):
        processes.append(popen(*args, **options))
        return processes[-1]

    monkeypatch.setattr(ffmpeg.subprocess, "Popen", remember)

    def interrupt(fraction: float) -> None:
        if fraction > render.PREPARATION:
            raise interruption

    with pytest.raises(interruption):
        render_short([scene], voice, [], str(tmp_path / "out.mp4"), on_progress=interrupt)
    assert processes[-1].poll() is not None
    assert sorted(path.name for path in tmp_path.iterdir()) == ["a.png", "voice.wav"]


@pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGINT for a single process")
def test_ctrl_c(tmp_path):
    voice = _write_voice(tmp_path / "voice.wav", 60.0)
    image = _write_image(tmp_path / "a.png")
    script = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from video import Scene, render_short\n"
        "render_short([Scene(sys.argv[2], 0, 60)], sys.argv[3], [], sys.argv[4])\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, SRC_DIR, image, voice, str(tmp_path / "out.mp4")],
        stderr=subprocess.PIPE,
    )
    try:
        partial = tmp_path / "out.part.mp4"
        deadline = time.monotonic() + 12
        while not partial.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert partial.exists()
        process.send_signal(signal.SIGINT)
        _, log = process.communicate(timeout=10)
    finally:
        process.kill()
    assert b"KeyboardInterrupt" in log
    assert sorted(path.name for path in tmp_path.iterdir()) == ["a.png", "voice.wav"]


# --- Thumbnails --------------------------------------------------------------------------


def test_extract_thumbnail(tmp_path, small):
    voice = _write_voice(tmp_path / "voice.wav", 2.0)
    red = _write_image(tmp_path / "a.png", color=(200, 0, 0))
    blue = _write_image(tmp_path / "b.png", color=(0, 0, 200))
    video = render_short(
        [Scene(red, 0, 1), Scene(blue, 1, 2)], voice, [], str(tmp_path / "out.mp4")
    )

    for at, channel in ((0, 0), (0.2, 0), (0.9, 2), (1, 2), (7, 2), (-1, 0)):
        path = extract_thumbnail(video, str(tmp_path / "new" / "thumbnail.jpg"), at)
        with Image.open(path) as image:
            assert image.format == "JPEG" and image.size == SMALL
            assert np.argmax(np.asarray(image).mean(axis=(0, 1))) == channel

    with pytest.raises(RenderError, match="thumbnail"):
        extract_thumbnail(voice, str(tmp_path / "no.jpg"))
