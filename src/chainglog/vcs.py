"""Version control and ROS package discovery helpers."""

from __future__ import annotations

import os
import re
import sys

from catkin_pkg.changelog_generator_vcs import LogEntry, get_vcs_client
from catkin_pkg.packages import find_package_paths

_VERSION_TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+$")


class VCS:
    """Handles version control operations and package mapping."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = os.fspath(path)
        try:
            self.client = get_vcs_client(self.path)
        except RuntimeError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

    def get_ros_package_paths(self) -> list[str]:
        return sorted(find_package_paths(self.path))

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
        """Return the most recent tag name and all log entries since that tag."""
        older_tag = from_tag if from_tag is not None else self.get_latest_tag()
        log_entries = self.client.get_log_entries(
            None,
            older_tag,
            skip_merges=skip_merges,
            only_merges=only_merges,
        )
        return older_tag, log_entries

    def format_log_message(self, msg: str) -> str:
        return self.client.replace_repository_references(msg)
