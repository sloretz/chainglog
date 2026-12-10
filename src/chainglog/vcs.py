"""Version control and ROS package discovery helpers."""

from __future__ import annotations

import os
import re
import subprocess

from catkin_pkg.changelog import CHANGELOG_FILENAME
from catkin_pkg.changelog_generator import (
    filter_package_changes,
    get_all_changes,
    get_forthcoming_changes,
    sorted_tags,
)
from catkin_pkg.changelog_generator_vcs import LogEntry, Tag, get_vcs_client
from catkin_pkg.packages import find_packages

from .models import (
    ChainglogError,
    PackageInfo,
    RepoChanges,
    dedupe_authors,
    extract_authors,
)

_CHERRY_PICK_RE = re.compile(
    r"^\s*\(cherry picked from commit ([0-9a-fA-F]{7,40})\b", re.MULTILINE
)


class VCS:
    """Handles version control operations and package mapping."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = os.fspath(path)
        try:
            self.client = get_vcs_client(self.path)
        except RuntimeError as e:
            raise ChainglogError(str(e)) from e

    def get_packages(self) -> list[PackageInfo]:
        """Discover all ROS packages under the repository root."""
        packages = find_packages(self.path)
        result: list[PackageInfo] = []
        for rel_path in sorted(packages):
            pkg = packages[rel_path]
            changelog_path = os.path.join(self.path, rel_path, CHANGELOG_FILENAME)
            result.append(
                PackageInfo(
                    name=pkg.name,
                    path=rel_path,
                    version=pkg.version,
                    changelog_path=os.path.normpath(changelog_path),
                    has_changelog=os.path.exists(changelog_path),
                )
            )
        return result

    def get_recent_changes(
        self,
        from_tag: str | None = None,
        skip_merges: bool = False,
        only_merges: bool = False,
    ) -> tuple[str | None, list[LogEntry]]:
        """Return the baseline tag name and all log entries since that tag."""
        try:
            if from_tag is not None:
                log_entries = self.client.get_log_entries(
                    None,
                    from_tag,
                    skip_merges=skip_merges,
                    only_merges=only_merges,
                )
                return from_tag, log_entries

            if self.client.get_tags():
                tag2log_entries = get_forthcoming_changes(
                    self.client,
                    skip_merges=skip_merges,
                    only_merges=only_merges,
                )
            else:
                tag2log_entries = get_all_changes(
                    self.client,
                    skip_merges=skip_merges,
                    only_merges=only_merges,
                )
        except RuntimeError as e:
            raise ChainglogError(str(e)) from e

        log_entries = next(
            entries for tag, entries in tag2log_entries.items() if tag.name is None
        )
        previous_tag = next(
            (t.name for t in sorted_tags(tag2log_entries.keys()) if t.name is not None),
            None,
        )
        return previous_tag, log_entries

    def inspect_changes(
        self,
        from_tag: str | None = None,
        skip_merges: bool = False,
        only_merges: bool = False,
    ) -> RepoChanges:
        """Inspect packages and changes affecting them since the baseline tag."""
        packages = self.get_packages()
        previous_tag, all_commits = self.get_recent_changes(
            from_tag=from_tag,
            skip_merges=skip_merges,
            only_merges=only_merges,
        )
        key = Tag(None)
        tag2entries = {key: all_commits}
        commits_by_package: dict[str, list[LogEntry]] = {}
        affected_entries = set()
        for pkg in packages:
            pkg_commits = filter_package_changes(tag2entries, pkg.path)[key]
            commits_by_package[pkg.path] = pkg_commits
            for entry in pkg_commits:
                affected_entries.add(entry)

        relevant_commits = []
        for entry in all_commits:
            if entry in affected_entries:
                relevant_commits.append(entry)
        return RepoChanges(
            repo_path=os.path.abspath(self.path),
            previous_tag=previous_tag,
            packages=packages,
            all_commits=all_commits,
            relevant_commits=relevant_commits,
            commits_by_package=commits_by_package,
        )

    def format_log_message(self, msg: str) -> str:
        return self.client.replace_repository_references(msg)

    def _read_git_commit(self, commit_sha: str) -> tuple[str, str] | None:
        """Return ``(author, message)`` for a local git commit SHA if reachable."""
        if self.client.type != "git":
            return None
        res = subprocess.run(
            ["git", "-C", self.path, "show", "-s", "--format=%aN%x00%B", commit_sha],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0 or "\x00" not in res.stdout:
            return None
        author, msg = res.stdout.split("\x00", 1)
        return author.strip(), msg

    def get_entry_authors(self, entry: LogEntry) -> list[str]:
        """Resolve contributor names from header, Co-authored-by trailers, and cherry-picks."""
        authors = extract_authors(entry.author, entry.msg)
        if not authors:
            for sha in _CHERRY_PICK_RE.findall(entry.msg or ""):
                upstream = self._read_git_commit(sha)
                if upstream is not None:
                    up_author, up_msg = upstream
                    authors.extend(extract_authors(up_author, up_msg))
        return dedupe_authors(authors)
