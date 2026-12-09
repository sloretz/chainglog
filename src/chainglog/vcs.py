"""Version control and ROS package discovery helpers."""

from __future__ import annotations

import os
import re

from catkin_pkg.changelog import CHANGELOG_FILENAME
from catkin_pkg.changelog_generator_vcs import LogEntry, get_vcs_client
from catkin_pkg.packages import find_package_paths, find_packages

from .models import ChainglogError, PackageInfo, RepoChanges

_VERSION_TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+$")


class VCS:
    """Handles version control operations and ROS package mapping."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = os.fspath(path)
        try:
            self.client = get_vcs_client(self.path)
        except RuntimeError as e:
            raise ChainglogError(str(e)) from e

    def get_ros_package_paths(self) -> list[str]:
        return sorted(find_package_paths(self.path))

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

    def get_latest_tag(self) -> str | None:
        """Return the most recent ancestor version tag, or most recent tag."""
        tags = self.client.get_tags()
        if not tags:
            return None
        for tag in tags:
            if _VERSION_TAG_RE.match(tag.name):
                return tag.name
        return tags[0].name

    def get_recent_changes(
        self,
        from_tag: str | None = None,
        skip_merges: bool = False,
        only_merges: bool = False,
    ) -> tuple[str | None, list[LogEntry]]:
        """Return the baseline tag name and all log entries since that tag."""
        older_tag = from_tag if from_tag is not None else self.get_latest_tag()
        log_entries = self.client.get_log_entries(
            None,
            older_tag,
            skip_merges=skip_merges,
            only_merges=only_merges,
        )
        return older_tag, log_entries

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
        pkg_paths = [p.path for p in packages]
        commits_by_package: dict[str, list[LogEntry]] = {
            p.path: [entry for entry in all_commits if entry.affects_path(p.path)]
            for p in packages
        }
        relevant_commits = [
            entry
            for entry in all_commits
            if any(entry.affects_path(pkg_path) for pkg_path in pkg_paths)
        ]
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
