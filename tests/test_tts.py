import os
import sys

import numpy as np
import pytest
import soundfile as sf

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from classes import Tts


@pytest.fixture(scope="module")
def model():
    """The real KittenTTS model, loaded once."""
    return Tts.KittenModel(Tts.KITTEN_MODEL)


@pytest.fixture
def tts(model, monkeypatch):
    monkeypatch.setattr(Tts, "get_tts_voice", lambda: "Jasper")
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
    text = "日本の桜は春の象徴です毎年多くの観光客が桜を見に訪れます" * 7
    with pytest.raises(Exception):
        tts._load_model()
        tts._model.generate(text, voice="Jasper")

    path = tts.synthesize(text, str(tmp_path / "audio.wav"))

    audio, sample_rate = sf.read(path)
    assert len(audio) / sample_rate > 10
    assert "only speaks English" in capsys.readouterr().out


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
