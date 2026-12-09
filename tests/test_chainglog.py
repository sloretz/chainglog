"""Unit tests for chainglog."""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from chainglog.ai import AI, DEFAULT_MODEL
from google.genai import errors


class AiTests(unittest.TestCase):
    def test_default_model_is_gemini_4_hydrogen(self):
        self.assertEqual(DEFAULT_MODEL, "gemini-4-hydrogen")
        fake_client = mock.MagicMock()
        with mock.patch("chainglog.ai.genai.Client", return_value=fake_client):
            ai = AI(api_key="test-key", verbose=False)
        self.assertEqual(ai.model, "gemini-4-hydrogen")

    def test_cleans_bullet_prefix_and_retries_503(self):
        mock_client = mock.MagicMock()
        mock_resp = mock.MagicMock()
        mock_resp.text = "* Fix ``bar_`` issue\nextra line"
        mock_client.models.generate_content.side_effect = [
            errors.ServerError(
                503,
                {
                    "error": {
                        "details": [
                            {
                                "@type": "type.googleapis.com/google.rpc.RetryInfo",
                                "retryDelay": "0s",
                            }
                        ]
                    }
                },
            ),
            mock_resp,
        ]
        with (
            mock.patch("chainglog.ai.genai.Client", return_value=mock_client),
            mock.patch("chainglog.ai.time.sleep") as mock_sleep,
        ):
            ai = AI(api_key="test-key", verbose=False)
            out = ai.summarize_commit("Fix bar_ issue")

        self.assertEqual(out, "Fix ``bar_`` issue extra line")
        mock_sleep.assert_called_once_with(0.0)

    def test_missing_api_key_raises_clear_error(self):
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch("chainglog.ai.keyring.get_password", return_value=None),
            self.assertRaises(RuntimeError),
        ):
            AI(verbose=False)


if __name__ == "__main__":
    unittest.main()
