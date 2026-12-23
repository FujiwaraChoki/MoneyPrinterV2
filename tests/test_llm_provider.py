import os
import sys
import unittest
from unittest.mock import Mock, patch


ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

# Other test modules may register a throwaway stand-in for llm_provider.
_existing_llm = sys.modules.get("llm_provider")
if _existing_llm is not None and not hasattr(_existing_llm, "generate_text"):
    sys.modules.pop("llm_provider", None)

import llm_provider


class GeminiLLMProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        llm_provider._selected_model = None

    def test_generate_text_uses_gemini_interactions_api(self) -> None:
        response = Mock()
        response.json.return_value = {
            "id": "inter-1",
            "status": "completed",
            "steps": [
                {"type": "thought", "summary": "Thinking..."},
                {
                    "type": "model_output",
                    "content": [{"type": "text", "text": "Hello Hydrogen!"}],
                },
            ],
        }
        response.raise_for_status = Mock()

        with (
            patch.object(llm_provider, "get_llm_provider", return_value="gemini"),
            patch.object(llm_provider, "get_gemini_api_mode", return_value="interactions"),
            patch.object(llm_provider, "get_gemini_api_key", return_value="test-key"),
            patch.object(
                llm_provider,
                "get_gemini_api_base_url",
                return_value="https://example.test/v1beta",
            ),
            patch.object(
                llm_provider, "get_gemini_text_model", return_value="gemini-4-hydrogen"
            ),
            patch.object(
                llm_provider.requests, "post", return_value=response
            ) as post_mock,
        ):
            result = llm_provider.generate_text("Write a hook")

        self.assertEqual(result, "Hello Hydrogen!")
        post_mock.assert_called_once()
        args, kwargs = post_mock.call_args
        self.assertEqual(args[0], "https://example.test/v1beta/interactions")
        self.assertEqual(kwargs["headers"]["x-goog-api-key"], "test-key")
        self.assertEqual(kwargs["json"]["model"], "gemini-4-hydrogen")
        self.assertEqual(kwargs["json"]["input"], "Write a hook")
        self.assertFalse(kwargs["json"]["store"])

    def test_interactions_non_completed_status_raises(self) -> None:
        response = Mock()
        response.json.return_value = {"status": "failed", "steps": []}
        response.raise_for_status = Mock()

        with (
            patch.object(llm_provider, "get_llm_provider", return_value="gemini"),
            patch.object(llm_provider, "get_gemini_api_mode", return_value="interactions"),
            patch.object(llm_provider, "get_gemini_api_key", return_value="test-key"),
            patch.object(
                llm_provider, "get_gemini_text_model", return_value="gemini-4-hydrogen"
            ),
            patch.object(llm_provider.requests, "post", return_value=response),
            self.assertRaises(RuntimeError) as ctx,
        ):
            llm_provider.generate_text("Write a hook")

        self.assertIn("failed", str(ctx.exception))

    def test_generate_text_supports_legacy_generate_content_mode(self) -> None:
        response = Mock()
        response.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": "Hello Short!"}],
                    }
                }
            ]
        }
        response.raise_for_status = Mock()

        with (
            patch.object(llm_provider, "get_llm_provider", return_value="gemini"),
            patch.object(
                llm_provider, "get_gemini_api_mode", return_value="generate_content"
            ),
            patch.object(llm_provider, "get_gemini_api_key", return_value="test-key"),
            patch.object(
                llm_provider,
                "get_gemini_api_base_url",
                return_value="https://example.test/v1beta",
            ),
            patch.object(
                llm_provider, "get_gemini_text_model", return_value="gemini-4-hydrogen"
            ),
            patch.object(
                llm_provider.requests, "post", return_value=response
            ) as post_mock,
        ):
            result = llm_provider.generate_text("Write a hook")

        self.assertEqual(result, "Hello Short!")
        args, kwargs = post_mock.call_args
        self.assertEqual(
            args[0],
            "https://example.test/v1beta/models/gemini-4-hydrogen:generateContent",
        )
        self.assertEqual(
            kwargs["json"]["contents"][0]["parts"][0]["text"], "Write a hook"
        )

    def test_generate_text_gemini_requires_api_key(self) -> None:
        with (
            patch.object(llm_provider, "get_llm_provider", return_value="gemini"),
            patch.object(llm_provider, "get_gemini_api_key", return_value=""),
            self.assertRaises(RuntimeError) as ctx,
        ):
            llm_provider.generate_text("Write a hook")

        self.assertIn("GEMINI_API_KEY", str(ctx.exception))

    def test_list_and_active_model_in_gemini_mode(self) -> None:
        with (
            patch.object(llm_provider, "get_llm_provider", return_value="gemini"),
            patch.object(
                llm_provider, "get_gemini_text_model", return_value="gemini-4-hydrogen"
            ),
        ):
            self.assertEqual(llm_provider.list_models(), ["gemini-4-hydrogen"])
            self.assertEqual(llm_provider.get_active_model(), "gemini-4-hydrogen")

    def test_interactions_falls_back_on_503(self) -> None:
        busy_resp = Mock(status_code=503)
        ok_resp = Mock(status_code=200)
        ok_resp.json.return_value = {
            "status": "completed",
            "steps": [
                {
                    "type": "model_output",
                    "content": [{"type": "text", "text": "Fallback OK"}],
                }
            ],
        }
        ok_resp.raise_for_status = Mock()

        with (
            patch.object(llm_provider, "get_llm_provider", return_value="gemini"),
            patch.object(llm_provider, "get_gemini_api_mode", return_value="interactions"),
            patch.object(llm_provider, "get_gemini_api_key", return_value="test-key"),
            patch.object(
                llm_provider, "get_gemini_text_model", return_value="gemini-4-hydrogen"
            ),
            patch.object(
                llm_provider.requests, "post", side_effect=[busy_resp, ok_resp]
            ) as post_mock,
        ):
            result = llm_provider.generate_text("Say OK")

        self.assertEqual(result, "Fallback OK")
        self.assertEqual(post_mock.call_count, 2)
        self.assertEqual(
            post_mock.call_args_list[0].kwargs["json"]["model"], "gemini-4-hydrogen"
        )
        self.assertEqual(
            post_mock.call_args_list[1].kwargs["json"]["model"], "gemini-helium"
        )

    def test_ollama_requires_selected_model(self) -> None:
        with (
            patch.object(llm_provider, "get_llm_provider", return_value="ollama"),
            self.assertRaises(RuntimeError) as ctx,
        ):
            llm_provider.generate_text("Write a hook")

        self.assertIn("Ollama", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
