"""Unit tests for chainglog."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from catkin_pkg.changelog import get_changelog_from_path
from catkin_pkg.package_version import get_forthcoming_label
from chainglog import cli
from chainglog.ai import AI, DEFAULT_MODEL
from google.genai import errors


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


class FakeAI:
    """Fake AI summarizer that avoids network calls during unit tests."""

    def __init__(self, model: str = DEFAULT_MODEL):
        self.model = model
        self.calls: list[str] = []

    def summarize_commit(self, message: str) -> str:
        self.calls.append(message)
        return f"Summary of: {message.splitlines()[0]}"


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


class ChangeFilteringTests(unittest.TestCase):
    def test_no_commits_does_nothing_and_can_error(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            before_a = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            before_b = (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8")

            with (
                mock.patch("chainglog.ai.AI") as ai_cls,
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()
                ai_cls.assert_not_called()

            self.assertEqual(
                (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8"),
                before_a,
            )
            self.assertEqual(
                (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8"),
                before_b,
            )

            with (
                mock.patch("chainglog.ai.AI") as ai_cls,
                mock.patch.object(
                    sys,
                    "argv",
                    ["chainglog", "update", str(repo), "--error-on-no-changes"],
                ),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main()
                self.assertEqual(ctx.exception.code, 1)
                ai_cls.assert_not_called()

    def test_non_package_commits_only_does_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "README.md").write_text("root docs\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "Update root README")

            before_a = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            with (
                mock.patch("chainglog.ai.AI") as ai_cls,
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()
                ai_cls.assert_not_called()

            self.assertEqual(
                (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8"),
                before_a,
            )

    def test_skips_summarizing_non_package_commits(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "README.md").write_text("root docs\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "Update root README")

            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Add foo to pkg_a")

            fake_ai = FakeAI()
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            self.assertEqual(len(fake_ai.calls), 1)
            self.assertIn("Add foo to pkg_a", fake_ai.calls[0])


class ChangelogUpdaterTests(unittest.TestCase):
    def test_empty_section_created_for_unchanged_package_forthcoming(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Add foo to pkg_a")

            fake_ai = FakeAI()
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            pkg_a_rst = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            pkg_b_rst = (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8")

            self.assertIn(
                "Forthcoming\n-----------\n* Summary of: Add foo to pkg_a\n",
                pkg_a_rst,
            )
            self.assertIn("Forthcoming\n-----------\n\n1.0.0 (2026-01-01)", pkg_b_rst)
            self.assertNotIn("Contributors:", pkg_b_rst.split("1.0.0")[0])

            self.assertEqual(get_forthcoming_label(pkg_a_rst), "Forthcoming")
            self.assertEqual(get_forthcoming_label(pkg_b_rst), "Forthcoming")
            get_changelog_from_path(str(repo / "pkg_a" / "CHANGELOG.rst"), "pkg_a")
            get_changelog_from_path(str(repo / "pkg_b" / "CHANGELOG.rst"), "pkg_b")

    def test_empty_section_created_with_explicit_version(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Fix bug in pkg_a")

            fake_ai = FakeAI()
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(
                    sys,
                    "argv",
                    ["chainglog", "update", str(repo), "--version", "1.0.1"],
                ),
            ):
                cli.main()

            pkg_b_rst = (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertIn("\n1.0.1 (", pkg_b_rst)
            cl_b = get_changelog_from_path(
                str(repo / "pkg_b" / "CHANGELOG.rst"),
                "pkg_b",
            )
            self.assertEqual(cl_b.get_content_of_version("1.0.1"), [])

    def test_existing_forthcoming_not_duplicated(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_b" / "CHANGELOG.rst").write_text(
                """^^^^^^^^^^^^^^^^^^^^^^^^^^^
Changelog for package pkg_b
^^^^^^^^^^^^^^^^^^^^^^^^^^^

Forthcoming
-----------

1.0.0 (2026-01-01)
------------------
* Initial release
* Contributors: Test User
""",
                encoding="utf-8",
            )
            _git(repo, "add", "pkg_b/CHANGELOG.rst")
            _git(repo, "commit", "-m", "Add forthcoming to pkg_b")
            _git(repo, "tag", "-f", "1.0.0")

            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Change pkg_a")

            fake_ai = FakeAI()
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            pkg_b_rst = (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertEqual(pkg_b_rst.count("Forthcoming"), 1)
            self.assertEqual(get_forthcoming_label(pkg_b_rst), "Forthcoming")

    def test_existing_forthcoming_with_new_commits_prepends(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "CHANGELOG.rst").write_text(
                """^^^^^^^^^^^^^^^^^^^^^^^^^^^
Changelog for package pkg_a
^^^^^^^^^^^^^^^^^^^^^^^^^^^

Forthcoming
-----------
* Existing manual note
* Contributors: Manual Author

1.0.0 (2026-01-01)
------------------
* Initial release
* Contributors: Test User
""",
                encoding="utf-8",
            )
            _git(repo, "add", "pkg_a/CHANGELOG.rst")
            _git(repo, "commit", "-m", "Manual changelog note")
            _git(repo, "tag", "-f", "1.0.0")

            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Add foo to pkg_a")

            fake_ai = FakeAI()
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            pkg_a_rst = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertEqual(pkg_a_rst.count("Forthcoming"), 1)
            self.assertIn("* Summary of: Add foo to pkg_a", pkg_a_rst)
            self.assertIn("* Existing manual note", pkg_a_rst)
            get_changelog_from_path(str(repo / "pkg_a" / "CHANGELOG.rst"), "pkg_a")

    def test_existing_forthcoming_promoted_when_version_given(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_b" / "CHANGELOG.rst").write_text(
                """^^^^^^^^^^^^^^^^^^^^^^^^^^^
Changelog for package pkg_b
^^^^^^^^^^^^^^^^^^^^^^^^^^^

Forthcoming
-----------

1.0.0 (2026-01-01)
------------------
* Initial release
* Contributors: Test User
""",
                encoding="utf-8",
            )
            _git(repo, "add", "pkg_b/CHANGELOG.rst")
            _git(repo, "commit", "-m", "Add forthcoming to pkg_b")
            _git(repo, "tag", "-f", "1.0.0")

            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Change pkg_a")

            fake_ai = FakeAI()
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(
                    sys,
                    "argv",
                    ["chainglog", "update", str(repo), "--version", "1.0.1"],
                ),
            ):
                cli.main()

            pkg_b_rst = (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertNotIn("Forthcoming", pkg_b_rst)
            self.assertIn("\n1.0.1 (", pkg_b_rst)

    def test_untagged_repo_inserts_under_header_not_at_eof(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "untagged"
            repo.mkdir()
            _git(repo, "init")
            _git(repo, "config", "user.name", "Test User")
            _git(repo, "config", "user.email", "test@example.com")
            _create_package(
                repo,
                ".",
                "solo_pkg",
                "0.1.0",
                """^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
Changelog for package solo_pkg
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
""",
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "Initial commit")

            fake_ai = FakeAI()
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            rst = (repo / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertEqual(get_forthcoming_label(rst), "Forthcoming")
            self.assertTrue(
                rst.startswith(
                    "^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\nChangelog for package solo_pkg"
                )
            )
            get_changelog_from_path(str(repo / "CHANGELOG.rst"), "solo_pkg")

    def test_catkin_prepare_release_accepts_generated_empty_sections(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Add foo to pkg_a")

            fake_ai = FakeAI()
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "Update changelogs")

            prepare_bin = Path(sys.executable).with_name("catkin_prepare_release")
            if prepare_bin.exists():
                subprocess.run(
                    [str(prepare_bin), "--no-push", "-y", "--bump", "patch"],
                    cwd=repo,
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertIn(
                    "1.0.1",
                    (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8"),
                )
                self.assertIn(
                    "<version>1.0.1</version>",
                    (repo / "pkg_b" / "package.xml").read_text(encoding="utf-8"),
                )
                self.assertEqual(
                    _git(repo, "describe", "--tags", "--exact-match"),
                    "1.0.1",
                )


if __name__ == "__main__":
    unittest.main()
