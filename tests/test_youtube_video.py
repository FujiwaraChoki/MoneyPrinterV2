"""Subtitles and the final video, with the real MoviePy, FFmpeg and Whisper."""

import base64
import json
import os
import re
import sys
import threading

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

import av
import numpy as np
import pytest
import soundfile as sf

from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config
from classes import YouTube as module
from classes.Tts import TTS
from classes.YouTube import VideoGenerationError, YouTube

FONT = os.path.join(ROOT_DIR, "fonts", "bold_font.ttf")
SENTENCE = "Don't stop now. Cats sleep for sixteen hours."


@pytest.fixture
def root(tmp_path, monkeypatch):
    for target in (config, module):
        monkeypatch.setattr(target, "ROOT_DIR", str(tmp_path))
    monkeypatch.setattr(module, "VIDEO_FPS", 10)
    _configure(tmp_path)
    return tmp_path


def _configure(root, **values):
    values = {"verbose": False, "font": FONT, "whisper_model": "tiny", **values}
    (root / "config.json").write_text(json.dumps(values))


@pytest.fixture
def youtube(root):
    """An instance with three images of different shapes and one second of sound."""
    youtube = YouTube("yt-1", "nick", "/no/profile", "space", "English")
    for name, size, color in (
        ("wide", (320, 180), (200, 0, 0)),
        ("tall", (90, 320), (0, 0, 200)),
        ("exact", (90, 160), (0, 100, 0)),
    ):
        path = root / f"{name}.png"
        Image.new("RGB", size, color).save(path)
        youtube.images.append(str(path))
    youtube.tts_path = _tone(root / "tts.wav", 1.2)
    return youtube


def _tone(path, seconds, volume=0.5, frequency=440):
    t = np.arange(int(24000 * seconds)) / 24000
    sf.write(str(path), volume * np.sin(2 * np.pi * frequency * t), 24000)
    return str(path)


def _use_srt(monkeypatch, youtube, text):
    monkeypatch.setattr(youtube, "generate_subtitles", lambda audio: youtube._write_srt(text))


def _read(path):
    """Decodes a video into its frames, its sound and its streams."""
    with av.open(path) as container:
        frames = [frame.to_ndarray(format="rgb24") for frame in container.decode(video=0)]
    with av.open(path) as container:
        sound = np.concatenate([f.to_ndarray() for f in container.decode(audio=0)], axis=1)
        video, audio = container.streams.video[0], container.streams.audio[0]
        info = {
            "video": video.codec_context.name,
            "pixels": video.codec_context.pix_fmt,
            "audio": audio.codec_context.name,
            "duration": container.duration / av.time_base,
            "audio_duration": float(audio.duration * audio.time_base),
        }
    return frames, sound, info


def _yellow_box(frame):
    """Finds the text: (left, top, right, bottom) of all yellow pixels, or None."""
    red, green, blue = (frame[..., i].astype(int) for i in range(3))
    rows, columns = np.where((red > 200) & (green > 200) & (blue < 90))
    if len(rows) < 200:
        return None
    return columns.min(), rows.min(), columns.max(), rows.max()


def test_subtitles_are_on_the_video(youtube, monkeypatch):
    # Issues 162 and 276
    _use_srt(monkeypatch, youtube, "1\n00:00:00,400 --> 00:00:00,800\nHello\n")

    path = youtube.combine()
    frames, sound, info = _read(path)

    # Formats that every Apple device plays, with the index in front of the data
    assert info["video"] == "h264"
    assert info["pixels"] == "yuv420p"
    assert info["audio"] == "aac"
    data = open(path, "rb").read()
    assert data.index(b"moov") < data.index(b"mdat")

    assert len(frames) == 12
    assert info["duration"] == pytest.approx(1.2, abs=0.1)
    assert np.abs(sound).max() > 0.3

    # Every image fills the screen
    assert frames[0].shape == (1920, 1080, 3)
    for index, color in ((1, (200, 0, 0)), (6, (0, 0, 200)), (11, (0, 100, 0))):
        for y, x in ((5, 5), (1914, 1074)):
            assert np.abs(frames[index][y, x].astype(int) - color).max() < 12

    visible = [_yellow_box(frame) is not None for frame in frames]
    assert visible == [False] * 4 + [True] * 4 + [False] * 4
    left, top, right, bottom = _yellow_box(frames[6])
    assert abs((left + right) / 2 - 540) < 25
    assert abs((top + bottom) / 2 - 960) < 40
    assert right - left > 200

    # Nothing is left in the working directory
    assert not [name for name in os.listdir() if "TEMP_MPY" in name]


def test_long_words_fit_on_the_screen(youtube, monkeypatch):
    _use_srt(monkeypatch, youtube, "1\n00:00:00,000 --> 00:00:01,200\nIncomprehensibilities")
    frames, _, _ = _read(youtube.combine())
    left, _, right, _ = _yellow_box(frames[3])
    assert left > 30 and right < 1050
    assert right - left > 800


def test_video_without_subtitles(youtube, monkeypatch, capsys):
    # Issues 114 and 275: the video is still created, and the reason is visible
    def fail(audio):
        raise RuntimeError("AssemblyAI found no speech in the audio")

    monkeypatch.setattr(youtube, "generate_subtitles", fail)
    frames, _, info = _read(youtube.combine())
    assert len(frames) == 12
    assert info["audio"] == "aac"
    assert "without subtitles: AssemblyAI found no speech" in capsys.readouterr().out


@pytest.mark.parametrize("song_seconds", [0.6, 3])
def test_music_is_quiet_and_ends_with_the_video(youtube, root, monkeypatch, song_seconds):
    _use_srt(monkeypatch, youtube, "")
    youtube.tts_path = _tone(root / "silence.wav", 1.2, volume=0)
    song = _tone(root / "song.wav", song_seconds, volume=0.9)
    monkeypatch.setattr(module, "choose_random_song", lambda: song)

    _, sound, info = _read(youtube.combine())

    assert info["audio_duration"] == pytest.approx(1.2, abs=0.1)
    assert 0.05 < np.abs(sound[:, :20000]).max() < 0.15


def test_unusable_song_and_image_are_skipped(youtube, root, monkeypatch, capsys):
    _use_srt(monkeypatch, youtube, "")
    (root / "song.mp3").write_bytes(b"not a song")
    (root / "wide.png").write_bytes(b"not an image")
    monkeypatch.setattr(module, "choose_random_song", lambda: str(root / "song.mp3"))

    frames, _, _ = _read(youtube.combine())

    assert frames[0][5, 5, 2] > 150
    output = capsys.readouterr().out
    assert "without music" in output
    assert "Skipping unreadable image" in output


def test_no_images(youtube):
    # Was a ZeroDivisionError, issues 225 and 266
    youtube.images = []
    with pytest.raises(VideoGenerationError, match="no images"):
        youtube.combine()


# Subtitle files


def test_subtitles_are_split_and_cut_off_at_the_end(youtube):
    path = youtube._write_srt(
        "1\n00:00:00,000 --> 00:00:02,000\nIt’s a small – world\n\n"
        "2\n00:00:02,000 --> 00:00:04,000\n日本の桜は春の象徴です毎年多くの\n\n"
        "3\n00:00:09,000 --> 00:00:10,000\nToo late"
    )
    subtitles = youtube._load_subtitles(path, 3.5)

    assert [text for _, text in subtitles] == [
        "It's a",
        "small -",
        "world",
        "日本の桜は春の象",
        "徴です毎年多くの",
    ]
    times = [time for times, _ in subtitles for time in times]
    assert times == sorted(times)
    assert times[-1] == 3.5


def test_last_subtitle_survives(youtube):
    # MoviePy drops it if the file does not end with a blank line
    path = youtube._write_srt("1\n00:00:00,000 --> 00:00:01,000\nOne")
    assert [text for _, text in youtube._load_subtitles(path, 5)] == ["One"]


def test_srt_is_utf8_whatever_the_system_uses(youtube):
    path = youtube._write_srt("1\n00:00:00,000 --> 00:00:01,000\nÜber 日本 \U0001F600")
    assert "Über 日本 \U0001F600" in open(path, encoding="utf-8").read()


def test_font_without_accents_is_replaced(youtube, capsys):
    # The bundled font draws nothing for "ö"
    assert youtube._find_subtitle_font("Hello world!") == FONT

    font = youtube._find_subtitle_font("schön")
    if font == FONT:
        # No other font on this system
        assert "missing: ö" in capsys.readouterr().out


def test_missing_font_file(youtube, root):
    _configure(root, font="gone.ttf")
    try:
        assert youtube._find_subtitle_font("Hello") in module.SUBTITLE_FALLBACK_FONTS
    except RuntimeError as e:
        assert "no usable font" in str(e)


# Speech to text


def test_whisper_falls_back_to_the_cpu(youtube, root, capsys):
    # The default "auto" selects an NVIDIA GPU even if the CUDA libraries are missing, and
    # float16 does not exist on a CPU: both ended in a video without subtitles
    _configure(root, whisper_device="cpu", whisper_compute_type="float16")
    path = TTS().synthesize(SENTENCE, str(root / "speech.wav"))

    text = open(youtube.generate_subtitles(path), encoding="utf-8").read()

    assert "don't stop" in text.lower()
    assert re.match(r"1\n00:00:0\d,\d{3} --> 00:00:0\d,\d{3}\n", text)
    assert "Using the CPU instead" in capsys.readouterr().out


def test_subtitles_do_not_run_ahead_of_the_voice(youtube, root):
    # Pauses within a segment were ignored: "dogs" was shown a second too early
    _configure(root, whisper_device="cpu")
    parts = []
    for text in ("Cats sleep a lot,", "and dogs run away from the noise."):
        audio, _ = sf.read(TTS().synthesize(text, str(root / "part.wav")))
        parts += [audio, np.zeros(int(24000 * 0.8))]
    second_part = (len(parts[0]) + len(parts[1])) / 24000
    path = str(root / "speech.wav")
    sf.write(path, np.concatenate(parts[:3]), 24000)

    subtitles = youtube._load_subtitles(youtube.generate_subtitles(path), 60)

    assert all(len(text) <= module.SUBTITLE_MAX_CHARS for _, text in subtitles)
    (start,) = [times[0] for times, text in subtitles if "dogs" in text]
    assert second_part - 0.2 < start < second_part + 1


def test_group_words(youtube):
    words = [
        (0.0, 0.3, " It's"), (0.35, 0.5, " a"), (0.5, 0.9, " small"), (1.0, 1.4, " world."),
        # After a pause, and without a duration
        (3.0, 3.0, " And"), (3.0, 3.0, " extraordinary"), (3.0, 3.6, " cats"), (3.6, 3.7, " "),
    ]

    subtitles = youtube._group_words(words)

    assert [text for _, _, text in subtitles] == ["It's a", "small", "world.", "And", "extraordinary", "cats"]
    assert [round(start, 2) for start, _, _ in subtitles] == [0.0, 0.5, 1.0, 3.0, 3.1, 3.2]
    # No flicker between words, but nothing is shown during a pause
    assert [round(end, 2) for _, end, _ in subtitles] == [0.5, 1.0, 1.4, 3.1, 3.2, 3.6]


def test_whisper_without_speech(youtube, root):
    _configure(root, whisper_device="cpu")
    silence = _tone(root / "silence.wav", 1.5, volume=0)
    with pytest.raises(RuntimeError, match="no speech"):
        youtube.generate_subtitles(silence)


class AssemblyAi(BaseHTTPRequestHandler):
    def _reply(self, content):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        content = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self):
        if self.path.endswith("/upload"):
            self._reply({"upload_url": "http://127.0.0.1/audio"})
        else:
            self._reply(self.server.transcript)

    def do_GET(self):
        if "/srt" in self.path:
            self._reply("1\n00:00:00,000 --> 00:00:01,000\nGrüße".encode())
        else:
            self._reply(self.server.transcript)

    def log_message(self, *args):
        pass


WORDS = [
    {"text": text, "start": start, "end": end, "confidence": 1}
    for text, start, end in (("Hello", 100, 500), ("cats", 2000, 2400), ("桜は", 2400, 2800))
]


@pytest.mark.parametrize(
    "result, expected",
    [
        ({"status": "completed", "text": "Grüße"}, None),
        ({"status": "completed", "text": "Hello cats 桜は", "words": WORDS}, None),
        # Issue 114: "Unable to create captions. Transcript text is empty"
        ({"status": "completed", "text": ""}, "found no speech"),
        ({"status": "error", "error": "File is corrupt"}, "File is corrupt"),
    ],
)
def test_assemblyai(youtube, root, monkeypatch, result, expected):
    server = ThreadingHTTPServer(("127.0.0.1", 0), AssemblyAi)
    server.transcript = {"id": "t1", "audio_url": "http://127.0.0.1/audio", **result}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        module.aai.settings, "base_url", f"http://127.0.0.1:{server.server_port}"
    )
    _configure(root, stt_provider="third_party_assemblyai", assembly_ai_api_key="key")
    try:
        if expected:
            with pytest.raises(RuntimeError, match=expected):
                youtube.generate_subtitles(youtube.tts_path)
        else:
            path = youtube.generate_subtitles(youtube.tts_path)
            content = open(path, encoding="utf-8").read()
            if "words" in result:
                assert "00:00:00,100 --> 00:00:00,500\nHello\n" in content
                assert "00:00:02,000 --> 00:00:02,800\ncats桜は\n" in content
            else:
                assert "Grüße" in content
    finally:
        server.shutdown()
        server.server_close()


def test_assemblyai_without_key(youtube, root):
    _configure(root, stt_provider="third_party_assemblyai")
    with pytest.raises(RuntimeError, match="assembly_ai_api_key"):
        youtube.generate_subtitles(youtube.tts_path)


# Everything together


class FakeServices(BaseHTTPRequestHandler):
    """Answers like Ollama and like the Gemini image API."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/api/chat"):
            prompt = body["messages"][0]["content"]
            if "Video Title" in prompt:
                reply = '"Why cats sleep so much #cats"'
            elif "Video Description" in prompt:
                reply = "All about sleepy cats."
            elif "Image Prompts" in prompt:
                reply = '```json\n["A sleeping cat.", "A lazy cat."]\n```'
            else:
                reply = SENTENCE
            content = {"model": body["model"], "message": {"role": "assistant", "content": reply}}
        else:
            buffer = BytesIO()
            Image.new("RGB", (90, 160), (0, 0, 200)).save(buffer, "PNG")
            data = {"mimeType": "image/png", "data": base64.b64encode(buffer.getvalue()).decode()}
            content = {"candidates": [{"content": {"parts": [{"inlineData": data}]}}]}
        content = json.dumps(content).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args):
        pass


def test_generate_video(root, monkeypatch, capsys):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeServices)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    _configure(
        root,
        ollama_base_url=url,
        nanobanana2_api_base_url=url,
        nanobanana2_api_key="key",
        # Whatever this computer has, there must be subtitles
        whisper_device="auto",
    )
    monkeypatch.setattr(module, "VIDEO_FPS", 5)
    monkeypatch.setattr("llm_provider._selected_model", "fake")
    # Generating a video does not need Firefox
    monkeypatch.setattr(module, "create_firefox", lambda path: pytest.fail("started Firefox"))
    youtube = YouTube("yt-1", "nick", "/no/profile", "cats", "English")
    try:
        path = youtube.generate_video(TTS(), topic="Why cats sleep")
    finally:
        server.shutdown()
        server.server_close()

    assert youtube.video_path == path
    assert youtube.metadata == {
        "title": "Why cats sleep so much #cats",
        "description": "All about sleepy cats.",
    }
    assert youtube.script == SENTENCE

    frames, sound, info = _read(path)
    assert 2 < info["duration"] < 8
    assert np.abs(sound).max() > 0.1
    shown = sum(_yellow_box(frame) is not None for frame in frames)
    assert shown > len(frames) / 2
    output = capsys.readouterr().out
    assert "[5/6] Generating the voiceover" in output
    assert "without subtitles" not in output
