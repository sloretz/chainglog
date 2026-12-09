from __future__ import annotations

import os
import sys

from catkin_pkg.changelog_generator import (
    get_all_changes,
    get_forthcoming_changes,
    sorted_tags,
)
from catkin_pkg.changelog_generator_vcs import LogEntry, get_vcs_client
from catkin_pkg.packages import find_package_paths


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

    def get_recent_changes(
        self,
        from_tag: str | None = None,
        skip_merges: bool = False,
        only_merges: bool = False,
    ) -> tuple[str | None, list[LogEntry]]:
        """Return the baseline tag name and all log entries since that tag."""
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

        log_entries = next(
            entries for tag, entries in tag2log_entries.items() if tag.name is None
        )
        previous_tag = next(
            (t.name for t in sorted_tags(tag2log_entries.keys()) if t.name is not None),
            None,
        )
        return previous_tag, log_entries

    def format_log_message(self, msg: str) -> str:
        return self.client.replace_repository_references(msg)
