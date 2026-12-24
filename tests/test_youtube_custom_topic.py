import os
import sys
import unittest
from unittest.mock import Mock
from unittest.mock import patch


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from classes.YouTube import YouTube


def _make_youtube() -> YouTube:
    """Builds a YouTube instance with every pipeline step after the topic
    selection replaced."""
    youtube = YouTube("id", "nickname", "/no/profile", "Personal finance", "English")
    youtube._writer.write_topic = Mock(return_value="LLM topic")
    youtube._get_recent_titles = Mock(return_value=["Old"])
    youtube.generate_script = Mock()
    youtube.generate_metadata = Mock()
    youtube.generate_prompts = Mock()
    youtube.generate_images = Mock()
    youtube.generate_script_to_speech = Mock()
    youtube.generate_captions = Mock()
    youtube.combine = Mock(return_value="video.mp4")
    return youtube


@patch("classes.YouTube.get_verbose", return_value=False)
@patch("classes.YouTube.check_image_provider", return_value=None)
@patch("config.load_config", return_value={})
class YouTubeCustomTopicTests(unittest.TestCase):
    def test_custom_topic_skips_llm_topic_generation(self, *_) -> None:
        youtube = _make_youtube()

        path = youtube.generate_video(Mock(), topic="Why index funds beat stock picking")

        youtube._writer.write_topic.assert_not_called()
        self.assertEqual(youtube.subject, "Why index funds beat stock picking")
        youtube.generate_script.assert_called_once()
        youtube.combine.assert_called_once()
        self.assertEqual(path, "video.mp4")
        self.assertEqual(youtube.video_path, os.path.abspath("video.mp4"))

    def test_no_topic_falls_back_to_llm_topic_generation(self, *_) -> None:
        youtube = _make_youtube()

        youtube.generate_video(Mock())

        youtube._writer.write_topic.assert_called_once_with(["Old"])
        self.assertEqual(youtube.subject, "LLM topic")

    def test_blank_topic_falls_back_to_llm_topic_generation(self, *_) -> None:
        youtube = _make_youtube()

        youtube.generate_video(Mock(), topic="   ")

        youtube._writer.write_topic.assert_called_once()
        self.assertEqual(youtube.subject, "LLM topic")

    def test_set_topic_normalizes_whitespace(self, *_) -> None:
        youtube = _make_youtube()

        stored = youtube.set_topic("  How to   budget\n on a low income  ")

        self.assertEqual(stored, "How to budget on a low income")
        self.assertEqual(youtube.subject, stored)

    def test_set_topic_rejects_empty_topic(self, *_) -> None:
        youtube = _make_youtube()

        with self.assertRaises(ValueError):
            youtube.set_topic("   ")


if __name__ == "__main__":
    unittest.main()
