"""Unit tests for chainglog."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from chainglog.ai import AI, _validate_summary_deterministically


def _fake_decision_response(choice: str):
    resp = mock.MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"answers": {"formatted_correctly": {"choice": choice}}}
    return resp


class AiValidationAndAuthTests(unittest.TestCase):
    def test_deterministic_checks_catch_empty_newlines_and_bullets(self):
        self.assertIsNone(_validate_summary_deterministically("Fix ``bar_`` issue"))
        self.assertIsNotNone(_validate_summary_deterministically(""))
        self.assertIsNotNone(_validate_summary_deterministically("Line 1\nLine 2"))
        self.assertIsNotNone(_validate_summary_deterministically("* Fix bug"))
        self.assertIsNotNone(_validate_summary_deterministically("- Fix bug"))

    def test_deterministic_failure_skips_decision_model_and_retries(self):
        mock_client = mock.MagicMock()
        bad_resp = mock.MagicMock()
        bad_resp.text = "* Fix bug\nextra line"
        good_resp = mock.MagicMock()
        good_resp.text = "Fix ``foo`` bug"
        mock_client.models.generate_content.side_effect = [bad_resp, good_resp]

        with (
            mock.patch("chainglog.ai.genai.Client", return_value=mock_client),
            mock.patch(
                "chainglog.ai.httpx.post", return_value=_fake_decision_response("yes")
            ) as mock_post,
        ):
            out = AI(api_key="test-key").summarize_commit("Fix foo bug")

        self.assertEqual(out, "Fix ``foo`` bug")
        self.assertEqual(mock_client.models.generate_content.call_count, 2)
        mock_post.assert_called_once()

    def test_decision_rejection_requests_correction_up_to_max_attempts(self):
        mock_client = mock.MagicMock()
        bad_rst = mock.MagicMock()
        bad_rst.text = "Fix `foo` bug"
        good_rst = mock.MagicMock()
        good_rst.text = "Fix ``foo`` bug"
        mock_client.models.generate_content.side_effect = [bad_rst, good_rst]

        with (
            mock.patch("chainglog.ai.genai.Client", return_value=mock_client),
            mock.patch(
                "chainglog.ai.httpx.post",
                side_effect=[
                    _fake_decision_response("no"),
                    _fake_decision_response("yes"),
                ],
            ) as mock_post,
        ):
            out = AI(api_key="test-key").summarize_commit("Fix foo bug")

        self.assertEqual(out, "Fix ``foo`` bug")
        self.assertEqual(mock_post.call_count, 2)

        # Raises when all 3 attempts fail validation
        mock_client.models.generate_content.reset_mock()
        mock_client.models.generate_content.side_effect = [bad_rst, bad_rst, bad_rst]
        with (
            mock.patch("chainglog.ai.genai.Client", return_value=mock_client),
            mock.patch(
                "chainglog.ai.httpx.post",
                return_value=_fake_decision_response("no"),
            ) as mock_post_fail,
            self.assertRaises(RuntimeError),
        ):
            AI(api_key="test-key").summarize_commit("Fix foo bug")

        self.assertEqual(mock_client.models.generate_content.call_count, 3)
        self.assertEqual(mock_post_fail.call_count, 3)

    def test_missing_api_key_raises_clear_error(self):
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch("chainglog.ai.keyring.get_password", return_value=None),
            self.assertRaises(RuntimeError),
        ):
            AI()


if __name__ == "__main__":
    unittest.main()
