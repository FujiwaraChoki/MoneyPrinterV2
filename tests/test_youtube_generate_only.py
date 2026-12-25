import os
import sys
import types
import unittest
from unittest.mock import Mock, patch


ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


def _stub_module(name: str, **attrs) -> None:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    module.__all__ = list(attrs.keys())
    sys.modules.setdefault(name, module)


_stub_module("kittentts", KittenTTS=object)
_stub_module("soundfile")
_stub_module("classes.Tts", TTS=object)
_stub_module("assemblyai")
_stub_module("moviepy")
_stub_module("moviepy.editor")
_stub_module("moviepy.video")
_stub_module("moviepy.video.fx")
_stub_module("moviepy.video.fx.all", crop=lambda *a, **k: None)
_stub_module("moviepy.video.tools")
_stub_module("moviepy.video.tools.subtitles", SubtitlesClip=object)
_stub_module("moviepy.config", change_settings=lambda *a, **k: None)
_stub_module("selenium_firefox")
_stub_module("selenium", webdriver=types.SimpleNamespace(Firefox=object))
_stub_module("selenium.webdriver", Firefox=object)
_stub_module("selenium.webdriver.common")
_stub_module("selenium.webdriver.common.by", By=object)
_stub_module("selenium.webdriver.firefox")
_stub_module("selenium.webdriver.firefox.service", Service=object)
_stub_module("selenium.webdriver.firefox.options", Options=object)
_stub_module("webdriver_manager")
_stub_module("webdriver_manager.firefox", GeckoDriverManager=object)

_existing_yt = sys.modules.get("classes.YouTube")
if _existing_yt is not None and not hasattr(
    getattr(_existing_yt, "YouTube", None), "generate_prompts"
):
    sys.modules.pop("classes.YouTube", None)

_existing_llm = sys.modules.get("llm_provider")
if _existing_llm is not None and not hasattr(_existing_llm, "generate_text"):
    sys.modules.pop("llm_provider", None)

with patch("config.get_imagemagick_path", return_value=""):
    from classes.YouTube import YouTube


class YouTubeGenerateOnlyTests(unittest.TestCase):
    def test_init_browser_false_skips_firefox(self) -> None:
        with patch.object(YouTube, "_init_browser") as init_mock:
            youtube = YouTube(
                account_uuid="acc-1",
                account_nickname="demo",
                fp_profile_path="",
                niche="Space facts",
                language="English",
                init_browser=False,
            )

        init_mock.assert_not_called()
        self.assertIsNone(youtube.browser)

    @patch("classes.YouTube.get_verbose", return_value=False)
    @patch("classes.YouTube.get_youtube_max_images", return_value=5)
    def test_generate_prompts_respects_max_images_cap(
        self, _max_mock, _verbose_mock
    ) -> None:
        youtube = YouTube(
            account_uuid="acc-1",
            account_nickname="demo",
            fp_profile_path="",
            niche="Space facts",
            language="English",
            init_browser=False,
        )
        youtube.subject = "Neutron stars"
        youtube.script = "A" * 600  # Previously triggered 200 image prompts!
        youtube.generate_response = Mock(
            return_value='```json\n["p1", "p2", "p3", "p4", "p5", "p6", "p7"]\n```'
        )

        prompts = youtube.generate_prompts()

        self.assertEqual(prompts, ["p1", "p2", "p3", "p4", "p5"])
        self.assertEqual(len(youtube.image_prompts), 5)

    @patch("classes.YouTube.get_verbose", return_value=False)
    def test_generate_prompts_extracts_embedded_json_array(
        self, _verbose_mock
    ) -> None:
        youtube = YouTube(
            account_uuid="acc-1",
            account_nickname="demo",
            fp_profile_path="",
            niche="Tech",
            language="English",
            init_browser=False,
        )
        youtube.subject = "Quantum bits"
        youtube.script = "Short script."
        youtube.generate_response = Mock(
            return_value='Here are your prompts: ["glowing qubit", "quantum chip"] Hope this helps!'
        )

        prompts = youtube.generate_prompts(max_images=4)

        self.assertEqual(prompts, ["glowing qubit", "quantum chip"])

    def test_combine_raises_clear_error_when_no_images(self) -> None:
        youtube = YouTube(
            account_uuid="acc-1",
            account_nickname="demo",
            fp_profile_path="",
            niche="Tech",
            language="English",
            init_browser=False,
        )
        youtube.images = []

        with self.assertRaises(RuntimeError) as ctx:
            youtube.combine()

        self.assertIn("GEMINI_API_KEY", str(ctx.exception))

    @patch("classes.YouTube.get_image_provider", return_value="auto")
    def test_generate_image_auto_falls_back_to_pollinations(
        self, _provider_mock
    ) -> None:
        youtube = YouTube(
            account_uuid="acc-1",
            account_nickname="demo",
            fp_profile_path="",
            niche="Tech",
            language="English",
            init_browser=False,
        )
        youtube.generate_image_nanobanana2 = Mock(return_value=None)
        youtube.generate_image_pollinations = Mock(return_value="/tmp/fallback.png")

        path = youtube.generate_image("futuristic city")

        self.assertEqual(path, "/tmp/fallback.png")
        youtube.generate_image_nanobanana2.assert_called_once_with("futuristic city")
        youtube.generate_image_pollinations.assert_called_once_with("futuristic city")


if __name__ == "__main__":
    unittest.main()
