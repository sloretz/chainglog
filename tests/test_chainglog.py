"""Unit tests for chainglog."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from chainglog.ai import AI, _validate_summary_deterministically
from chainglog.vcs import VCS


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _create_package(
    repo: Path,
    rel_dir: str,
    name: str,
    version: str = "1.0.0",
    changelog_text: str | None = None,
) -> Path:
    pkg_dir = repo / rel_dir if rel_dir != "." else repo
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "package.xml").write_text(
        f"""<?xml version="1.0"?>
<package format="3">
  <name>{name}</name>
  <version>{version}</version>
  <description>Test package {name}</description>
  <maintainer email="test@example.com">Test</maintainer>
  <license>Apache-2.0</license>
</package>
""",
        encoding="utf-8",
    )
    if changelog_text is not None:
        (pkg_dir / "CHANGELOG.rst").write_text(changelog_text, encoding="utf-8")
    return pkg_dir


def _init_multi_pkg_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")

    _create_package(
        repo,
        "pkg_a",
        "pkg_a",
        "1.0.0",
        """^^^^^^^^^^^^^^^^^^^^^^^^^^^
Changelog for package pkg_a
^^^^^^^^^^^^^^^^^^^^^^^^^^^

1.0.0 (2026-01-01)
------------------
* Initial release
* Contributors: Test User
""",
    )
    _create_package(
        repo,
        "pkg_b",
        "pkg_b",
        "1.0.0",
        """^^^^^^^^^^^^^^^^^^^^^^^^^^^
Changelog for package pkg_b
^^^^^^^^^^^^^^^^^^^^^^^^^^^

1.0.0 (2026-01-01)
------------------
* Initial release
* Contributors: Test User
""",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Initial release")
    _git(repo, "tag", "1.0.0")
    return repo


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


class VcsAndCliFlagTests(unittest.TestCase):
    def test_uses_get_forthcoming_changes_and_rejects_non_version_latest_tag(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Add foo")

            tag, entries = VCS(repo).get_recent_changes()
            self.assertEqual(tag, "1.0.0")
            self.assertEqual(len(entries), 1)

            _git(repo, "tag", "ci-snapshot")
            with self.assertRaises(RuntimeError):
                VCS(repo).get_recent_changes()

            tag_override, entries_override = VCS(repo).get_recent_changes(
                from_tag="1.0.0"
            )
            self.assertEqual(tag_override, "1.0.0")
            self.assertEqual(len(entries_override), 1)


if __name__ == "__main__":
    unittest.main()
