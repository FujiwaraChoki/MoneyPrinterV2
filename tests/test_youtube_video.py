"""When every word is spoken, and a whole video with the real voice, Whisper and FFmpeg."""

import base64
import json
import os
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

import cache
import config
import drafts
from classes import YouTube as module
from classes.Tts import TTS
from classes.YouTube import YouTube
from storyboard import StoryScene, VideoGenerationError
from video import CAPTION_PRESETS

FONT = os.path.join(ROOT_DIR, "fonts", "bold_font.ttf")
SENTENCES = ["Don't stop now.", "Cats sleep for sixteen hours."]


@pytest.fixture
def root(tmp_path, monkeypatch):
    for target in (config, cache, drafts, module):
        monkeypatch.setattr(target, "ROOT_DIR", str(tmp_path))
    _configure(tmp_path)
    return tmp_path


def _configure(root, **values):
    values = {"verbose": False, "font": FONT, "whisper_model": "tiny", "whisper_device": "cpu", **values}
    (root / "config.json").write_text(json.dumps(values))


@pytest.fixture
def youtube(root):
    """An instance with two scenes and three seconds of sound."""
    youtube = YouTube("yt-1", "nick", "/no/profile", "space", "English")
    youtube.scenes = [
        StoryScene(sentence, "prompt", str(root / f"{number}.png"))
        for number, sentence in enumerate(SENTENCES)
    ]
    youtube.script = " ".join(SENTENCES)
    youtube.tts_path = _tone(root / "tts.wav", 3)
    return youtube


def _tone(path, seconds, volume=0.5):
    t = np.arange(int(24000 * seconds)) / 24000
    sf.write(str(path), volume * np.sin(2 * np.pi * 440 * t), 24000)
    return str(path)


# When something is said


def test_times_of_the_voice_are_used(youtube, monkeypatch):
    monkeypatch.setattr(youtube, "transcribe", lambda path: pytest.fail("not needed"))

    class FakeTts:
        def synthesize(self, text, path):
            self.last_words = [
                (0.1, 0.4, "Don't"), (0.4, 0.8, "stop"), (0.8, 1.2, "now"),
                (1.8, 2.0, "Cats"), (2.0, 2.2, "sleep"), (2.2, 2.4, "for"),
                (2.4, 2.7, "sixteen"), (2.7, 3.0, "hours"),
            ]
            return _tone(path, 3)

    youtube.generate_script_to_speech(FakeTts())
    words = youtube.generate_captions()

    assert words[2] == (0.8, 1.2, "now.")
    assert [(scene.start, round(scene.end, 2)) for scene in youtube.scenes] == [(0.0, 1.7), (pytest.approx(1.7), 3.0)]


def test_failed_speech_recognition_estimates_the_times(youtube, monkeypatch, capsys):
    # Issues 114 and 275: the reason is visible, and the video has captions anyway
    def fail(path):
        raise RuntimeError("AssemblyAI found no speech in the audio")

    monkeypatch.setattr(youtube, "transcribe", fail)
    words = youtube.generate_captions()
    assert " ".join(text for _, _, text in words) == youtube.script
    assert 0.8 < youtube.scenes[0].end < 1.3
    assert "estimating the times of the captions: AssemblyAI found no speech" in capsys.readouterr().out


def test_whisper(youtube, root, capsys):
    # float16 does not exist on a CPU, which ended in a video without captions. Pauses were
    # ignored: words were shown a second too early.
    _configure(root, whisper_compute_type="float16")
    parts = []
    for sentence in SENTENCES:
        audio, _ = sf.read(TTS().synthesize(sentence, str(root / "part.wav")))
        parts += [audio, np.zeros(int(24000 * 0.8))]
    # The voice itself starts with a bit of silence
    silent_samples = int(np.argmax(np.abs(parts[2]) > 0.02))
    spoken_at = (len(parts[0]) + len(parts[1]) + silent_samples) / 24000
    youtube.tts_path = str(root / "speech.wav")
    sf.write(youtube.tts_path, np.concatenate(parts[:3]), 24000)

    words = youtube.generate_captions()

    assert " ".join(text for _, _, text in words) == youtube.script
    (start,) = [start for start, _, text in words if text == "Cats"]
    assert start == pytest.approx(spoken_at, abs=0.5)
    assert youtube.scenes[1].start == pytest.approx(start - 0.1, abs=0.05)
    assert "Using the CPU instead" in capsys.readouterr().out


def test_whisper_without_speech(youtube, root):
    silence = _tone(root / "silence.wav", 1.5, volume=0)
    with pytest.raises(RuntimeError, match="no speech"):
        youtube.transcribe(silence)


@pytest.mark.parametrize(
    "language, code", [("English", "en"), ("Deutsch", "de"), ("Norwegian", "no"), ("Klingon", None)]
)
def test_speech_language(root, language, code):
    assert YouTube("1", "n", "/p", "space", language)._get_speech_language() == code


class AssemblyAi(BaseHTTPRequestHandler):
    def _reply(self, content):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.endswith("/transcript"):
            self.server.requests.append(json.loads(body))
        content = json.dumps(content).encode()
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
        self._reply(self.server.transcript)

    def log_message(self, *args):
        pass


HEARD = [
    {"text": text, "start": start, "end": end, "confidence": 1}
    for text, start, end in (("Hello", 100, 500), ("cats", 2000, 2400))
]


@pytest.mark.parametrize(
    "language, result, expected",
    [
        ("German", {"status": "completed", "text": "Hello cats", "words": HEARD}, None),
        ("Klingon", {"status": "completed", "text": "Hello cats", "words": HEARD}, None),
        # Issue 114: "Unable to create captions. Transcript text is empty"
        ("German", {"status": "completed", "text": ""}, "found no speech"),
        ("German", {"status": "error", "error": "File is corrupt"}, "File is corrupt"),
    ],
)
def test_assemblyai(root, monkeypatch, language, result, expected):
    import assemblyai

    server = ThreadingHTTPServer(("127.0.0.1", 0), AssemblyAi)
    server.transcript = {"id": "t1", "audio_url": "http://127.0.0.1/audio", **result}
    server.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        assemblyai.settings, "base_url", f"http://127.0.0.1:{server.server_port}"
    )
    _configure(root, stt_provider="third_party_assemblyai", assembly_ai_api_key="key")
    youtube = YouTube("yt-1", "nick", "/no/profile", "space", language)
    audio = _tone(root / "audio.wav", 0.5)
    try:
        if expected:
            with pytest.raises(RuntimeError, match=expected):
                youtube.transcribe(audio)
        else:
            assert youtube.transcribe(audio) == [(0.1, 0.5, "Hello"), (2.0, 2.4, "cats")]
        (request,) = server.requests
        if language == "German":
            assert request["language_code"] == "de"
        else:
            assert request["language_detection"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_assemblyai_without_key(youtube, root):
    _configure(root, stt_provider="third_party_assemblyai")
    with pytest.raises(RuntimeError, match="assembly_ai_api_key"):
        youtube.transcribe(youtube.tts_path)


# The video


@pytest.mark.parametrize(
    "name, style, warns",
    [("clean", "clean", False), ("none", None, False), ("fancy", "bold", True)],
)
def test_caption_style(youtube, root, monkeypatch, capsys, name, style, warns):
    _configure(root, caption_style=name, threads=3)
    calls = []

    def render_short(scenes, voice, words, output, **options):
        calls.append((scenes, words, options))
        options["on_progress"](0.5)
        return output

    monkeypatch.setattr(module, "render_short", render_short)
    progress = []
    youtube._on_progress = lambda *args: progress.append(args)
    youtube.words = [(0.0, 1.0, "word")]
    youtube.scenes[0].end = youtube.scenes[1].start = 1.0
    youtube.scenes[1].end = 3.0

    youtube.combine()

    (scenes, words, options), = calls
    assert [(scene.start, scene.end) for scene in scenes] == [(0.0, 1.0), (1.0, 3.0)]
    assert options["caption_style"] == (CAPTION_PRESETS[style] if style else None)
    assert options["threads"] == 3
    assert len(words) == (1 if style else 0)
    assert progress == [("render", 0.5, "Rendering the video")]
    assert ("Unknown caption_style" in capsys.readouterr().out) is warns


def test_no_images(youtube):
    # Was a ZeroDivisionError, issues 225 and 266
    youtube.scenes = []
    with pytest.raises(VideoGenerationError, match="no images"):
        youtube.combine()


class FakeServices(BaseHTTPRequestHandler):
    """Answers like Ollama and like the Gemini image API."""

    COLORS = {"stop sign": (200, 0, 0), "sleeping cat": (0, 0, 200)}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/api/chat"):
            properties = (body.get("format") or {}).get("properties") or {}
            if "scenes" in properties:
                reply = {
                    "facts": ["Cats sleep a lot."],
                    "payoff": "They sleep.",
                    "visual_style": "Watercolor",
                    "scenes": [
                        {"narration": sentence, "image_prompt": prompt, "second_image_prompt": ""}
                        for sentence, prompt in zip(SENTENCES, self.COLORS, strict=True)
                    ],
                }
            else:
                reply = {"title": "Why cats sleep", "description": "Sleepy cats.", "tags": ["cats"]}
            message = {"role": "assistant", "content": json.dumps(reply)}
            content = {"model": body["model"], "message": message}
        else:
            prompt = body["contents"][0]["parts"][0]["text"]
            (color,) = [color for name, color in self.COLORS.items() if name in prompt]
            buffer = BytesIO()
            Image.new("RGB", (90, 160), color).save(buffer, "PNG")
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
        ollama_model="fake",
        nanobanana2_api_base_url=url,
        nanobanana2_api_key="key",
        script_sentence_length=2,
    )
    # Generating a video does not need Firefox
    monkeypatch.setattr("youtube_studio.create_firefox", lambda path: pytest.fail("started Firefox"))
    youtube = YouTube("yt-1", "nick", "/no/profile", "cats", "English")
    try:
        path = youtube.generate_video(TTS(), topic="Why cats sleep")
    finally:
        server.shutdown()
        server.server_close()

    assert youtube.video_path == path
    assert youtube.metadata == {
        "title": "Why cats sleep",
        "description": "Sleepy cats.\n\n#Cats",
        "tags": ["cats"],
    }
    assert youtube.script == " ".join(SENTENCES)

    with av.open(path) as container:
        stream = container.streams.video[0]
        assert (stream.width, stream.height, stream.average_rate) == (1080, 1920, 30)
        times, corners, yellow = [], [], []
        for frame in container.decode(video=0):
            if frame.pts * stream.time_base * 3 % 1:
                continue
            pixels = frame.to_ndarray(format="rgb24").astype(int)
            times.append(float(frame.pts * stream.time_base))
            corners.append(pixels[40, 40])
            red, green, blue = (pixels[..., channel] for channel in range(3))
            yellow.append(int(((red > 200) & (green > 180) & (blue < 90)).sum()) > 200)

    # Every image is shown while its sentence is spoken
    change = youtube.scenes[1].start
    assert 0.5 < change < youtube.scenes[1].end - 0.5
    for time, corner in zip(times, corners, strict=True):
        if abs(time - change) > 0.4:
            assert np.argmax(corner) == (0 if time < change else 2), (time, corner)
    assert sum(yellow) > len(yellow) / 2

    output = capsys.readouterr().out
    assert "[5/7] Generating the voiceover" in output
    assert "estimating the times" not in output
