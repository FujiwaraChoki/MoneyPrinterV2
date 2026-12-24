import asyncio
import http.server
import json
import os
import re
import sys
import threading

from io import BytesIO
from xml.sax.saxutils import escape

import numpy as np
import onnxruntime
import pytest
import soundfile as sf

from aiohttp import web

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config
from classes import Tts


@pytest.fixture(autouse=True)
def settings(tmp_path_factory, monkeypatch):
    """Uses a temporary config.json. Returns a function that writes it."""
    root = tmp_path_factory.mktemp("root")
    monkeypatch.setattr(config, "ROOT_DIR", str(root))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def configure(**values):
        (root / "config.json").write_text(json.dumps(values), encoding="utf-8")

    configure()
    return configure


@pytest.fixture(scope="module")
def model():
    """The real KittenTTS model, loaded once. It is faster with a few threads than with
    all of them, especially while other tests are running."""
    create_session = onnxruntime.InferenceSession
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 4
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(onnxruntime, "InferenceSession", lambda path: create_session(path, options))
        return Tts.KittenModel(Tts.KITTEN_MODEL)


@pytest.fixture
def tts(model, monkeypatch):
    monkeypatch.setattr(Tts, "KittenModel", lambda name: model)
    return Tts.TTS()


def test_writes_audible_wav_and_creates_folder(tts, tmp_path):
    path = tts.synthesize("Hi.", str(tmp_path / "new" / "audio.wav"))

    audio, sample_rate = sf.read(path)
    assert sample_rate == Tts.KITTEN_SAMPLE_RATE
    assert audio.ndim == 1
    assert 0.3 < len(audio) / sample_rate < 5
    assert np.abs(audio).max() > 0.05


@pytest.mark.parametrize("text", ["", "   \n", None, "...", "?! ..."])
def test_text_without_words_is_a_clear_error(tts, tmp_path, text):
    with pytest.raises(Tts.TTSError, match="no text"):
        tts.synthesize(text, str(tmp_path / "audio.wav"))
    assert not (tmp_path / "audio.wav").exists()


def test_long_text_without_punctuation(tts, tmp_path, capsys):
    # Issue 119: the model fails on this text, it is too long for a single run
    text = "日本の桜は春の象徴です毎年多くの観光"
    tts._load_model()
    with pytest.raises(Exception, match="invalid expand shape"):
        tts._model.generate(text * 2, voice="Jasper")

    path = tts.synthesize(text * 2, str(tmp_path / "audio.wav"))

    audio, sample_rate = sf.read(path)
    assert len(audio) / sample_rate > 10
    assert "only speaks English" in capsys.readouterr().out


@pytest.mark.parametrize("text", ["日本の桜は春の象徴です" * 18, "some words " * 18])
def test_long_text_is_split_until_it_fits(tts, tmp_path, text):
    class SmallModel:
        """Fails like the real one, without the time that it needs to speak."""

        available_voices = ["Jasper"]

        def generate(self, text, voice):
            if len(text) > 30:
                raise ValueError("invalid expand shape")
            self.spoken.append(text)
            return np.full((1, len(text)), len(self.spoken) / 100)

        def __init__(self):
            self.spoken = []

    model = tts._model = SmallModel()
    path = tts.synthesize(text, str(tmp_path / "audio.wav"))

    # Everything is spoken once, in the right order, and nothing is cut inside of a word
    assert "".join(model.spoken).replace(" ", "") == text.replace(" ", "")
    assert len(model.spoken) >= 8
    if " " in text:
        assert {word for part in model.spoken for word in part.split()} == {"some", "words"}
    audio, _ = sf.read(path)
    assert len(audio) == sum(len(part) for part in model.spoken)
    assert (np.diff(audio) >= 0).all()


def test_model_failure_is_reported(tts, tmp_path):
    class BrokenModel:
        available_voices = ["Jasper"]

        def generate(self, text, voice):
            raise ValueError("onnx says no")

    tts._model = BrokenModel()
    with pytest.raises(Tts.TTSError, match="onnx says no"):
        tts.synthesize("A sentence that is long enough to be split.", str(tmp_path / "a.wav"))


def test_unwritable_file_is_reported(tts, tmp_path):
    (tmp_path / "audio.wav").mkdir()
    with pytest.raises(Tts.TTSError, match="Could not write"):
        tts.synthesize("Hi.", str(tmp_path / "audio.wav"))


def test_unknown_voice_lists_the_available_ones(model, monkeypatch, tmp_path):
    monkeypatch.setattr(Tts, "KittenModel", lambda name: model)
    monkeypatch.setattr(Tts, "get_tts_voice", lambda: "en_us_001")
    with pytest.raises(Tts.TTSError, match="en_us_001.*Jasper"):
        Tts.TTS().synthesize("Hi.", str(tmp_path / "audio.wav"))


def test_voice_can_be_corrected_without_loading_the_model_again(model, monkeypatch, tmp_path):
    loaded, voices = [], ["Nope", "bella"]
    monkeypatch.setattr(Tts, "KittenModel", lambda name: loaded.append(name) or model)
    monkeypatch.setattr(Tts, "get_tts_voice", lambda: voices.pop(0))
    tts = Tts.TTS()

    with pytest.raises(Tts.TTSError, match="Nope"):
        tts.synthesize("Hi.", str(tmp_path / "audio.wav"))
    tts.synthesize("Hi.", str(tmp_path / "audio.wav"))

    assert tts._voice == "Bella"
    assert len(loaded) == 1


def test_failed_model_download_is_reported(monkeypatch, tmp_path):
    def fail(name):
        raise OSError("no route to host")

    monkeypatch.setattr(Tts, "KittenModel", fail)
    # Creating the instance must not load anything
    tts = Tts.TTS()
    with pytest.raises(Tts.TTSError, match="internet connection.*no route to host"):
        tts.synthesize("Hi.", str(tmp_path / "audio.wav"))


@pytest.mark.parametrize(
    "text, sentences",
    [
        ("Don't stop. It's 3.5 percent!", ["Don't stop.", "It's 3 point 5 percent!"]),
        ("It costs $15.50 now", ["It costs $15.50 now"]),
        ("One\n\n- \n\nTwo", ["One", "Two"]),
        ("桜は春です。毎年です！", ["桜は春です。", "毎年です！"]),
    ],
)
def test_split_sentences(tts, text, sentences):
    assert tts._split_sentences(text) == sentences


# Languages


@pytest.mark.parametrize(
    "language, locale",
    [
        ("English", "en-US"),
        (" german ", "de-DE"),
        ("Deutsch", "de-DE"),
        ("de", "de-DE"),
        ("de_CH", "de-CH"),
        ("Swiss German", "de-CH"),
        ("es-AR", "es-ES"),
        ("Portuguese (Brazil)", "pt-BR"),
        ("European Portuguese", "pt-PT"),
        ("Portuguese (Portugal)", "pt-PT"),
        ("Spanish (Mexico)", "es-MX"),
        ("Spanish (Latin America)", "es-MX"),
        ("es-419", "es-MX"),
        ("Spanish (Argentina)", "es-ES"),
        ("English (UK)", "en-GB"),
        ("English (IN)", "en-IN"),
        ("English in simple words", "en-US"),
        ("French (Canada)", "fr-CA"),
        ("Canadian French", "fr-CA"),
        ("German (Switzerland)", "de-CH"),
        ("Deutsch (Österreich)", "de-AT"),
        ("Dutch, Belgium", "nl-BE"),
        ("Chinese (Traditional)", "zh-TW"),
        ("Chinese (Hong Kong)", "zh-HK"),
        ("中文（台灣）", "zh-TW"),
        ("zh-Hant", "zh-TW"),
        ("zh_Hant_HK", "zh-HK"),
        ("zh-Hans-CN", "zh-CN"),
        ("TÜRKÇE", "tr-TR"),
        ("日本語", "ja-JP"),
        ("no", "nb-NO"),
        ("Klingon", None),
        ("xx", None),
        ("", None),
    ],
)
def test_find_locale(language, locale):
    assert Tts.find_locale(language) == locale


def test_automatic_engine(settings):
    settings(tts_provider="auto")
    engines = {name: Tts.choose_tts_provider(name) for name in ("English", "en-GB", "", "German")}
    assert engines == {"English": "kitten", "en-GB": "kitten", "": "kitten", "German": "edge"}


def test_kitten_warns_about_other_languages(tts, tmp_path, capsys):
    tts.language = "German"
    tts.synthesize("Hallo.", str(tmp_path / "audio.wav"))
    output = capsys.readouterr().out
    assert "a text in German will not be" in output
    assert "tts_provider" in output
    assert tts.last_words is None


def test_unknown_engine(settings, tmp_path):
    settings(tts_provider="espeak")
    with pytest.raises(config.ConfigError, match="espeak.*kitten"):
        Tts.TTS().synthesize("Hi.", str(tmp_path / "audio.wav"))


# Edge


def _tone(seconds, audio_format="MP3", channels=1):
    samples = 0.3 * np.sin(np.arange(int(24000 * seconds)) / 10)
    buffer = BytesIO()
    sf.write(buffer, np.column_stack([samples] * channels), 24000, format=audio_format)
    return buffer.getvalue()


@pytest.fixture
def edge(settings, monkeypatch):
    """A local server that speaks the protocol of the Edge service."""
    settings(tts_provider="edge")
    server = EdgeServer()
    monkeypatch.setattr("edge_tts.communicate.WSS_URL", f"ws://127.0.0.1:{server.port}/speech?a=b")
    monkeypatch.setattr("edge_tts.voices.VOICE_LIST", f"http://127.0.0.1:{server.port}/voices?a=b")
    delays = server.delays = []
    monkeypatch.setattr(Tts.time, "sleep", delays.append)
    yield server
    server.stop()


class EdgeServer:
    def __init__(self):
        self.requests = []
        self.words = []
        self.failures = 0
        self.missing_voices = set()
        self.voices = []
        self._loop = asyncio.new_event_loop()
        started = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(started,), daemon=True)
        self._thread.start()
        assert started.wait(10)

    def _run(self, started):
        async def start():
            app = web.Application()
            app.router.add_get("/speech", self.speak)
            app.router.add_get("/voices", self.list_voices)
            self._runner = web.AppRunner(app)
            await self._runner.setup()
            await web.TCPSite(self._runner, "127.0.0.1", 0).start()
            self.port = self._runner.addresses[0][1]

        self._loop.run_until_complete(start())
        self._loop.call_soon(started.set)
        self._loop.run_forever()
        self._loop.run_until_complete(self._runner.cleanup())
        self._loop.close()

    def stop(self):
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)

    async def list_voices(self, request):
        return web.json_response([{"ShortName": name} for name in self.voices])

    async def speak(self, request):
        if self.failures:
            self.failures -= 1
            return web.Response(status=503)

        socket = web.WebSocketResponse()
        await socket.prepare(request)
        speech_config = (await socket.receive()).data
        ssml = (await socket.receive()).data
        voice = re.search(r"<voice name='(?:[^']*\((\S+), (\S+)\)|([^']*))'", ssml)
        name = voice[3] or f"{voice[1]}-{voice[2]}"
        self.requests.append((name, speech_config, ssml))

        await socket.send_str("Path:turn.start\r\n\r\n{}")
        if name not in self.missing_voices:
            for start, duration, text in self.words:
                data = {
                    "Offset": int(start * 10_000_000),
                    "Duration": int(duration * 10_000_000),
                    "text": {"Text": escape(text)},
                }
                body = json.dumps({"Metadata": [{"Type": "WordBoundary", "Data": data}]})
                await socket.send_str(f"Path:audio.metadata\r\n\r\n{body}")
            audio = _tone(1)
            for part in (audio[:1000], audio[1000:]):
                header = b"X-RequestId:1\r\nContent-Type:audio/mpeg\r\nPath:audio\r\n"
                await socket.send_bytes(len(header).to_bytes(2, "big") + header + part)
        await socket.send_str("Path:turn.end\r\n\r\n{}")
        await socket.close()
        return socket


def test_edge_speech_with_word_times(edge, tmp_path):
    edge.words = [(0.1, 0.2, "Tom"), (0.3, 0.1, "&"), (0.4, 0.2, "Jerry"), (0.7, 0.3, "3,50 €")]
    tts = Tts.TTS("German")

    path = tts.synthesize("„Tom & Jerry“ – 3,50 €!", str(tmp_path / "new" / "audio.wav"))

    ((voice, speech_config, _),) = edge.requests
    assert voice == "de-DE-ChristophNeural"
    assert '"wordBoundaryEnabled":"true"' in speech_config
    with sf.SoundFile(path) as file:
        assert (file.format, file.channels, file.samplerate) == ("WAV", 1, 24000)
        assert 0.9 < file.frames / file.samplerate < 1.2
        assert np.abs(file.read()).max() > 0.1
    assert [word.text for word in tts.last_words] == ["„Tom", "&", "Jerry“", "3,50 €!"]
    start, end, _ = tts.last_words[2]
    assert (start, end) == (pytest.approx(0.4), pytest.approx(0.6))


def test_edge_works_inside_of_an_event_loop(edge, tmp_path):
    async def main():
        return Tts.TTS().synthesize("Hi", str(tmp_path / "audio.wav"))

    assert os.path.exists(asyncio.run(main()))


def test_word_times_of_the_last_text_are_removed(edge, settings, tmp_path):
    edge.words = [(0.1, 0.2, "Hi")]
    tts = Tts.TTS()
    tts.synthesize("Hi", str(tmp_path / "audio.wav"))
    assert tts.last_words == [(pytest.approx(0.1), pytest.approx(0.3), "Hi")]
    with pytest.raises(Tts.TTSError):
        tts.synthesize("", str(tmp_path / "audio.wav"))
    assert tts.last_words is None


@pytest.mark.parametrize(
    "configured, language, voice",
    [
        ("de-CH-LeniNeural", "German", "de-CH-LeniNeural"),
        ("en-US-AvaMultilingualNeural", "German", "en-US-AvaMultilingualNeural"),
        ("en-US-AvaNeural", "German", "de-DE-ChristophNeural"),
        ("wuu-CN-XiaotongNeural", "Shanghainese", "wuu-CN-XiaotongNeural"),
    ],
)
def test_configured_edge_voice(edge, settings, tmp_path, capsys, configured, language, voice):
    settings(tts_provider="edge", edge_tts_voice=configured)
    Tts.TTS(language).synthesize("Hi", str(tmp_path / "audio.wav"))
    assert edge.requests[0][0] == voice
    assert ("does not speak German" in capsys.readouterr().out) == (voice != configured)


def test_unknown_language_is_a_clear_error(edge, tmp_path):
    with pytest.raises(Tts.TTSError, match="Klingon.*edge_tts_voice"):
        Tts.TTS("Klingon").synthesize("nuqneH", str(tmp_path / "audio.wav"))
    assert edge.requests == []


def test_edge_connection_problems_are_retried(edge, tmp_path):
    edge.failures = 2
    Tts.TTS().synthesize("Hi", str(tmp_path / "audio.wav"))
    assert edge.delays == [2, 4]

    edge.failures = 99
    with pytest.raises(Tts.TTSError, match="HTTP 503.*internet connection") as error:
        Tts.TTS().synthesize("Hi", str(tmp_path / "audio.wav"))
    assert "ws://" not in str(error.value)


def test_removed_edge_voice_is_replaced(edge, tmp_path):
    edge.missing_voices = {"de-DE-ChristophNeural"}
    edge.voices = ["de-AT-A", "de-DE-ChristophNeural", "de-DE-NewNeural"]
    Tts.TTS("German").synthesize("Hallo", str(tmp_path / "audio.wav"))
    assert [name for name, _, _ in edge.requests] == ["de-DE-ChristophNeural", "de-DE-NewNeural"]


# OpenAI-compatible


@pytest.fixture
def speech_api(settings):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            server.requests.append((self.path, self.headers.get("Authorization"), body))
            self.send_response(server.status)
            self.send_header("Content-Length", str(len(server.reply)))
            self.end_headers()
            self.wfile.write(server.reply)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.requests, server.status, server.reply = [], 200, _tone(0.5, "WAV", channels=2)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    settings(
        tts_provider="openai",
        openai_api_key="only-for-openai",
        openai_tts_base_url=f"http://127.0.0.1:{server.server_port}/v1/",
        openai_tts_model="kokoro",
        openai_tts_voice="af_heart",
    )
    yield server
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("audio_format", ["WAV", "MP3"])
def test_openai_speech(speech_api, tmp_path, audio_format):
    # Not every server respects the requested format
    speech_api.reply = _tone(0.5, audio_format, channels=2)
    tts = Tts.TTS("German")
    path = tts.synthesize("Hallo.", str(tmp_path / "audio.wav"))

    assert speech_api.requests == [
        (
            "/v1/audio/speech",
            None,
            {"model": "kokoro", "voice": "af_heart", "input": "Hallo.", "response_format": "wav"},
        )
    ]
    with sf.SoundFile(path) as file:
        assert (file.format, file.channels) == ("WAV", 1)
        assert file.frames / file.samplerate == pytest.approx(0.5, abs=0.1)
    assert tts.last_words is None


def test_long_text_is_sent_in_parts(speech_api, tmp_path):
    text = " ".join(f"This is sentence number {number}." for number in range(300))
    path = Tts.TTS().synthesize(text, str(tmp_path / "audio.wav"))

    parts = [body["input"] for _, _, body in speech_api.requests]
    assert " ".join(parts) == text
    assert len(parts) > 1
    assert all(len(part) <= 4000 and part.endswith(".") for part in parts)
    assert sf.info(path).duration == pytest.approx(0.5 * len(parts))


@pytest.mark.parametrize("text", ["word " * 2000, "x" * 9000, "桜は春です。" * 1500])
def test_split_text_loses_nothing(text):
    parts = Tts._split_text(text, 4000)
    assert "".join(parts).replace(" ", "") == text.replace(" ", "")
    assert all(0 < len(part) <= 4000 for part in parts)


def test_openai_speech_errors(speech_api, settings, tmp_path):
    output = str(tmp_path / "audio.wav")
    speech_api.reply = b'{"detail": "no audio"}'
    with pytest.raises(Tts.TTSError, match="something else than audio"):
        Tts.TTS().synthesize("Hi", output)

    speech_api.status, speech_api.reply = 400, b'{"error": {"message": "Unknown voice"}}'
    with pytest.raises(Tts.TTSError, match="Unknown voice"):
        Tts.TTS().synthesize("Hi", output)

    settings(tts_provider="openai")
    with pytest.raises(Tts.TTSError, match="openai_tts_model"):
        Tts.TTS().synthesize("Hi", output)
    settings(tts_provider="openai", openai_tts_model="gpt-4o-mini-tts")
    with pytest.raises(Tts.TTSError, match="openai_tts_api_key"):
        Tts.TTS().synthesize("Hi", output)
