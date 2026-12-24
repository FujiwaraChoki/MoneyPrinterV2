import os
import re
import unicodedata

import numpy as np
import soundfile as sf
from kittentts import KittenTTS as KittenModel

from config import ROOT_DIR, get_tts_voice
from status import info, warning

KITTEN_MODEL = "KittenML/kitten-tts-mini-0.8"
KITTEN_SAMPLE_RATE = 24000

# Text of this length always fits into the model, so a failure has another cause
MIN_SPLIT_LENGTH = 20


class TTSError(RuntimeError):
    """
    Raised when no speech could be generated.
    """


class TTS:
    """
    Class for Text-to-Speech using KittenTTS.
    """

    def __init__(self) -> None:
        """
        Constructor for TTS Class. The model is loaded on first use.

        Returns:
            None
        """
        self._model = None
        self._voice = ""

    def _load_model(self) -> None:
        """
        Loads the KittenTTS model.

        Returns:
            None
        """
        if self._model is not None:
            return

        info(" => Loading the TTS model (downloaded on first use)...")
        try:
            self._model = KittenModel(KITTEN_MODEL)
        except Exception as e:
            raise TTSError(
                f"Could not load the TTS model {KITTEN_MODEL}. The first run needs an "
                f"internet connection to download it. Details: {e}"
            ) from e

    def _select_voice(self) -> None:
        """
        Selects the configured voice. The model must be loaded.

        Returns:
            None
        """
        configured = str(get_tts_voice()).strip()
        voices = {voice.lower(): voice for voice in self._model.available_voices}
        voice = voices.get(configured.lower())
        if voice is None:
            raise TTSError(
                f"Unknown tts_voice '{configured}' in config.json. "
                f"Available voices: {', '.join(self._model.available_voices)}"
            )

        self._voice = voice

    def _split_sentences(self, text: str) -> list[str]:
        """
        Splits a text into sentences that can be spoken.

        Args:
            text (str): The text

        Returns:
            sentences (list[str]): The sentences that contain at least one letter or digit
        """
        # KittenTTS ends a sentence at every dot, "3.5" would become "three, five".
        # Amounts like "$5.50" are fine that way.
        text = re.sub(r"(?<![$€£\d,])(\d[\d,]*)\.(?=\d)", r"\1 point ", text)

        parts = re.split(r"(?<=[.!?…])\s+|(?<=[。！？।؟])\s*|\n+", text)
        return [
            part.strip()
            for part in parts
            if any(character.isalnum() for character in part)
        ]

    def _generate(self, text: str) -> np.ndarray:
        """
        Generates the audio for a sentence. The model only accepts a limited number of
        phonemes, which depends on the content and not on the length of the text, so
        sentences that are too long are halved until they fit.

        Args:
            text (str): The sentence

        Returns:
            audio (np.ndarray): The audio samples
        """
        try:
            return np.asarray(self._model.generate(text, voice=self._voice)).reshape(-1)
        except Exception as e:
            if len(text) < MIN_SPLIT_LENGTH:
                raise TTSError(f"Speech generation failed for '{text}': {e}") from e

        # Not every language uses spaces
        middle = len(text) // 2
        spaces = [match.start() for match in re.finditer(r"\s", text)]
        cut = min(spaces, key=lambda index: abs(index - middle), default=middle)
        if not text[:cut].strip() or not text[cut:].strip():
            cut = middle

        halves = [half for half in (text[:cut], text[cut:]) if self._split_sentences(half)]
        return np.concatenate([self._generate(half.strip()) for half in halves])

    def synthesize(
        self, text: str, output_file: str = os.path.join(ROOT_DIR, ".mp", "audio.wav")
    ) -> str:
        """
        Converts text to speech.

        Args:
            text (str): The text to speak
            output_file (str): Path of the WAV file to write

        Returns:
            output_file (str): Path of the written WAV file

        Raises:
            TTSError: If the text contains nothing to speak or the generation fails
        """
        sentences = self._split_sentences(str(text or ""))
        if not sentences:
            raise TTSError("There is no text to convert to speech.")

        letters = [character for character in text if character.isalpha()]
        latin = [c for c in letters if unicodedata.name(c, "").startswith("LATIN")]
        if len(latin) < len(letters) / 2:
            warning(
                "KittenTTS only speaks English. Text in another script will not be "
                "pronounced correctly."
            )

        self._load_model()
        # Read for every text, config.json can change while the app is running
        self._select_voice()
        audio = np.concatenate([self._generate(sentence) for sentence in sentences])
        if audio.size == 0:
            raise TTSError("The TTS model returned no audio.")

        try:
            os.makedirs(os.path.dirname(os.path.abspath(output_file)), exist_ok=True)
            sf.write(output_file, audio, KITTEN_SAMPLE_RATE)
        except (OSError, sf.SoundFileError) as e:
            raise TTSError(f"Could not write the audio to {output_file}: {e}") from e

        return output_file
