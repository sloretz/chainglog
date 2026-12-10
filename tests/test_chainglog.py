"""Unit tests for chainglog."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from catkin_pkg.changelog import get_changelog_from_path
from catkin_pkg.package_version import get_forthcoming_label

import chainglog
from chainglog import ChainglogError, MissingApiKeyError, cli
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


class FakeAI:
    """Fake AI summarizer that avoids network calls during unit tests."""

    def __init__(self, summary_text: str, model: str = chainglog.DEFAULT_MODEL):
        self.summary_text = summary_text
        self.model = model
        self.calls: list[str] = []
        self.summarize_commit = mock.MagicMock(side_effect=self._summarize)

    def _summarize(self, message: str) -> str:
        self.calls.append(message)
        return self.summary_text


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
            self.assertRaises(ChainglogError),
        ):
            AI(api_key="test-key").summarize_commit("Fix foo bug")

        self.assertEqual(mock_client.models.generate_content.call_count, 3)
        self.assertEqual(mock_post_fail.call_count, 3)

    def test_missing_api_key_raises_clear_error(self):
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch("chainglog.ai.keyring.get_password", return_value=None),
            self.assertRaises(MissingApiKeyError),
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
            with self.assertRaises(ChainglogError):
                VCS(repo).get_recent_changes()

            tag_override, entries_override = VCS(repo).get_recent_changes(
                from_tag="1.0.0"
            )
            self.assertEqual(tag_override, "1.0.0")
            self.assertEqual(len(entries_override), 1)


class ChangeFilteringTests(unittest.TestCase):
    def test_no_commits_errors(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            before_a = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            before_b = (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8")

            with (
                mock.patch("chainglog.ai.AI") as ai_cls,
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main()
                self.assertEqual(ctx.exception.code, 1)
                ai_cls.assert_not_called()

            self.assertEqual(
                (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8"),
                before_a,
            )
            self.assertEqual(
                (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8"),
                before_b,
            )

    def test_non_package_commits_only_errors(self):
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
                with self.assertRaises(SystemExit) as ctx:
                    cli.main()
                self.assertEqual(ctx.exception.code, 1)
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

            fake_ai = FakeAI("Summary of Add foo")
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            fake_ai.summarize_commit.assert_called_once()
            self.assertIn("Add foo to pkg_a", fake_ai.summarize_commit.call_args[0][0])

    def test_multi_package_commit_summarized_once_and_preserves_order(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "a1.txt").write_text("a1\n", encoding="utf-8")
            (repo / "pkg_b" / "b1.txt").write_text("b1\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/a1.txt", "pkg_b/b1.txt")
            _git(repo, "commit", "-m", "Older shared change")

            (repo / "pkg_b" / "b2.txt").write_text("b2\n", encoding="utf-8")
            _git(repo, "add", "pkg_b/b2.txt")
            _git(repo, "commit", "-m", "Newer pkg_b change")

            fake_ai = FakeAI("")
            fake_ai.summarize_commit.side_effect = lambda msg: msg.strip()
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            self.assertEqual(fake_ai.summarize_commit.call_count, 2)
            pkg_b_changelog = (repo / "pkg_b" / "CHANGELOG.rst").read_text(
                encoding="utf-8"
            )
            self.assertLess(
                pkg_b_changelog.index("Newer pkg_b change"),
                pkg_b_changelog.index("Older shared change"),
            )


class ChangelogFormattingAndInsertionTests(unittest.TestCase):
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

            fake_ai = FakeAI("Initial implementation")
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
            self.assertIn(
                "Forthcoming\n-----------\n* Initial implementation\n* Contributors: Test User\n",
                rst,
            )
            get_changelog_from_path(str(repo / "CHANGELOG.rst"), "solo_pkg")

    def test_missing_tag_in_changelog_inserts_above_first_section(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            # Tag 1.0.1 exists in git, but pkg_a's CHANGELOG.rst only mentions 1.0.0
            _git(repo, "tag", "1.0.1")
            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Add foo")

            fake_ai = FakeAI("Add foo")
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            rst = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertLess(rst.index("Forthcoming"), rst.index("1.0.0 (2026-01-01)"))
            get_changelog_from_path(str(repo / "pkg_a" / "CHANGELOG.rst"), "pkg_a")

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

            fake_ai = FakeAI("Summary of Add foo")
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            pkg_a_rst = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertEqual(pkg_a_rst.count("Forthcoming"), 1)
            self.assertIn("* Summary of Add foo", pkg_a_rst)
            self.assertIn("* Existing manual note", pkg_a_rst)
            get_changelog_from_path(str(repo / "pkg_a" / "CHANGELOG.rst"), "pkg_a")

    def test_existing_forthcoming_promoted_when_version_given(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "CHANGELOG.rst").write_text(
                """^^^^^^^^^^^^^^^^^^^^^^^^^^^
Changelog for package pkg_a
^^^^^^^^^^^^^^^^^^^^^^^^^^^

Forthcoming
-----------
* Existing manual note

1.0.0 (2026-01-01)
------------------
* Initial release
* Contributors: Test User
""",
                encoding="utf-8",
            )
            _git(repo, "add", "pkg_a/CHANGELOG.rst")
            _git(repo, "commit", "-m", "Add forthcoming to pkg_a")
            _git(repo, "tag", "-f", "1.0.0")

            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Change pkg_a")

            fake_ai = FakeAI("Summary of Change pkg_a")
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(
                    sys,
                    "argv",
                    ["chainglog", "update", str(repo), "--version", "1.0.1"],
                ),
            ):
                cli.main()

            pkg_a_rst = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertNotIn("Forthcoming", pkg_a_rst)
            self.assertIn("\n1.0.1 (", pkg_a_rst)
            self.assertIn("* Summary of Change pkg_a", pkg_a_rst)
            self.assertIn("* Existing manual note", pkg_a_rst)


class EmptySectionTests(unittest.TestCase):
    def test_empty_section_created_for_unchanged_package_forthcoming(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Add foo to pkg_a")

            fake_ai = FakeAI("Summary of Add foo")
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            pkg_a_rst = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            pkg_b_rst = (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8")

            self.assertIn("Forthcoming\n-----------\n* Summary of Add foo\n", pkg_a_rst)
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

            fake_ai = FakeAI("Summary of Fix bug")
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

    def test_existing_forthcoming_not_duplicated_for_unchanged_package(self):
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

            fake_ai = FakeAI("Summary of Change pkg_a")
            with (
                mock.patch("chainglog.ai.AI", return_value=fake_ai),
                mock.patch.object(sys, "argv", ["chainglog", "update", str(repo)]),
            ):
                cli.main()

            pkg_b_rst = (repo / "pkg_b" / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertEqual(pkg_b_rst.count("Forthcoming"), 1)
            self.assertEqual(get_forthcoming_label(pkg_b_rst), "Forthcoming")


class PackageDiscoveryTests(unittest.TestCase):
    def test_vcs_raises_chainglog_error_on_non_repo(self):
        with tempfile.TemporaryDirectory() as td, self.assertRaises(ChainglogError):
            VCS(td)

    def test_inspect_changes_discovers_packages_and_versions(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Add foo")

            changes = VCS(repo).inspect_changes()
            self.assertTrue(changes.has_changes)
            self.assertEqual(changes.previous_tag, "1.0.0")
            self.assertEqual([p.name for p in changes.packages], ["pkg_a", "pkg_b"])
            self.assertEqual([p.version for p in changes.packages], ["1.0.0", "1.0.0"])
            self.assertEqual([p.name for p in changes.changed_packages], ["pkg_a"])
            self.assertEqual([p.name for p in changes.unchanged_packages], ["pkg_b"])


class PythonApiTests(unittest.TestCase):
    def test_dry_run_and_apply_api(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Feature in pkg_a")

            before_a = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")

            fake_client = mock.MagicMock()
            fake_client.models.generate_content.return_value.text = "Summary of Feature"
            with (
                mock.patch("chainglog.ai.genai.Client", return_value=fake_client),
                mock.patch(
                    "chainglog.ai.httpx.post",
                    return_value=_fake_decision_response("yes"),
                ),
            ):
                vcs = VCS(repo)
                changes = vcs.inspect_changes()
                ai = AI(api_key="test-key")
                summaries = chainglog.summarize_changes(changes, ai, vcs)
                plan = chainglog.plan_changelog_updates(
                    changes,
                    summaries,
                    date="2026-12-09",
                )

            self.assertFalse(plan.applied)
            self.assertEqual(
                [u.status for u in plan.package_updates],
                [
                    chainglog.PackageUpdateStatus.UPDATED,
                    chainglog.PackageUpdateStatus.EMPTY_SECTION,
                ],
            )
            self.assertEqual(len(plan.updated_files), 2)
            self.assertTrue(all(u.diff for u in plan.package_updates))
            self.assertEqual(
                (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8"),
                before_a,
            )

            applied = chainglog.apply_changelog_updates(plan)
            self.assertTrue(applied.applied)
            self.assertIn(
                "* Summary of Feature",
                (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8"),
            )

    def test_plan_errors_on_no_changes_and_cli_dry_run(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            vcs = VCS(repo)
            no_changes = vcs.inspect_changes()
            self.assertFalse(no_changes.has_changes)
            with self.assertRaises(chainglog.NoChangesError):
                chainglog.plan_changelog_updates(no_changes, [])

            (repo / "pkg_a" / "foo.txt").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/foo.txt")
            _git(repo, "commit", "-m", "Change pkg_a")

            fake_client = mock.MagicMock()
            fake_client.models.generate_content.return_value.text = "Summary"
            with (
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
                mock.patch("chainglog.ai.genai.Client", return_value=fake_client),
                mock.patch(
                    "chainglog.ai.httpx.post",
                    return_value=_fake_decision_response("yes"),
                ),
                mock.patch.object(
                    sys,
                    "argv",
                    ["chainglog", "update", str(repo), "--dry-run", "--quiet"],
                ),
            ):
                cli.main()
            self.assertNotIn(
                "Forthcoming",
                (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8"),
            )

    def test_create_missing_changelog(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            _create_package(repo, "pkg_c", "pkg_c", "1.0.0", changelog_text=None)
            _git(repo, "add", "pkg_c")
            _git(repo, "commit", "-m", "Add pkg_c")

            fake_client = mock.MagicMock()
            fake_client.models.generate_content.return_value.text = "Add pkg_c"
            with (
                mock.patch("chainglog.ai.genai.Client", return_value=fake_client),
                mock.patch(
                    "chainglog.ai.httpx.post",
                    return_value=_fake_decision_response("yes"),
                ),
            ):
                vcs = VCS(repo)
                changes = vcs.inspect_changes()
                ai = AI(api_key="test-key")
                summaries = chainglog.summarize_changes(changes, ai, vcs)
                plan = chainglog.plan_changelog_updates(
                    changes, summaries, create_missing=True
                )
                res = chainglog.apply_changelog_updates(plan)

            self.assertTrue((repo / "pkg_c" / "CHANGELOG.rst").exists())
            self.assertEqual(len(res.updated_files), 3)


class ContributorAttributionTests(unittest.TestCase):
    def test_excludes_mergify_and_uses_coauthors_and_cherry_pick_origin(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))

            # Commit on a side branch authored by Original Author (reachable in git DB)
            _git(repo, "checkout", "-b", "rolling")
            (repo / "pkg_a" / "cherry.txt").write_text("1\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/cherry.txt")
            _git(
                repo,
                "-c",
                "user.name=Original Author",
                "-c",
                "user.email=orig@example.com",
                "commit",
                "-m",
                "Fix cherry pick bug",
            )
            orig_sha = _git(repo, "rev-parse", "HEAD")

            # Back on main branch after 1.0.0:
            _git(repo, "checkout", "main")
            # 1) Mergify cherry-pick WITH Co-authored-by trailer
            (repo / "pkg_a" / "backport.txt").write_text("2\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/backport.txt")
            _git(
                repo,
                "-c",
                "user.name=mergify[bot]",
                "-c",
                "user.email=37929162+mergify[bot]@users.noreply.github.com",
                "commit",
                "-m",
                (
                    "Backport feature (#12)\n\n"
                    f"(cherry picked from commit {orig_sha})\n\n"
                    "Co-authored-by: Jane Doe <jane@example.com>\n"
                    "Co-authored-by: Claude <noreply@anthropic.com>\n"
                ),
            )
            # 2) Mergify cherry-pick WITHOUT Co-authored-by trailer (falls back to orig_sha)
            (repo / "pkg_a" / "cherry_only.txt").write_text("3\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/cherry_only.txt")
            _git(
                repo,
                "-c",
                "user.name=mergify[bot]",
                "-c",
                "user.email=37929162+mergify[bot]@users.noreply.github.com",
                "commit",
                "-m",
                f"Backport fix (#13)\n\n(cherry picked from commit {orig_sha})\n",
            )
            # 3) Normal human commit WITH Co-authored-by trailer
            (repo / "pkg_a" / "pair.txt").write_text("4\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/pair.txt")
            _git(
                repo,
                "-c",
                "user.name=Alice Dev",
                "-c",
                "user.email=alice@example.com",
                "commit",
                "-m",
                (
                    "Add pair feature\n\n"
                    "Co-authored-by: Bob Dev <bob@example.com>\n"
                    "Co-authored-by: Alice Dev <alice@example.com>\n"
                ),
            )

            fake_ai = FakeAI("Summary line")
            vcs = VCS(repo)
            changes = vcs.inspect_changes()
            summaries = chainglog.summarize_changes(changes, fake_ai, vcs)
            plan = chainglog.plan_changelog_updates(changes, summaries)
            chainglog.apply_changelog_updates(plan)

            pkg_a_rst = (repo / "pkg_a" / "CHANGELOG.rst").read_text(encoding="utf-8")
            self.assertNotIn("mergify[bot]", pkg_a_rst)
            self.assertIn(
                "* Contributors: Alice Dev, Bob Dev, Claude, Jane Doe, Original Author",
                pkg_a_rst,
            )

    def test_mergify_only_commit_without_origin_omits_contributors_line(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_multi_pkg_repo(Path(td))
            (repo / "pkg_a" / "bot.txt").write_text("x\n", encoding="utf-8")
            _git(repo, "add", "pkg_a/bot.txt")
            _git(
                repo,
                "-c",
                "user.name=mergify[bot]",
                "-c",
                "user.email=37929162+mergify[bot]@users.noreply.github.com",
                "commit",
                "-m",
                "Backport (#99)\n\n(cherry picked from commit deadbeef1234567)\n",
            )

            fake_ai = FakeAI("Summary line")
            vcs = VCS(repo)
            changes = vcs.inspect_changes()
            summaries = chainglog.summarize_changes(changes, fake_ai, vcs)
            plan = chainglog.plan_changelog_updates(changes, summaries)
            pkg_a_update = next(
                u for u in plan.package_updates if u.package.name == "pkg_a"
            )
            self.assertNotIn("mergify[bot]", pkg_a_update.updated_content)
            self.assertNotIn(
                "* Contributors:", pkg_a_update.updated_content.split("1.0.0")[0]
            )


if __name__ == "__main__":
    unittest.main()
