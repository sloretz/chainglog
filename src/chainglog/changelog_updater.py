from __future__ import annotations

import datetime
import os
import re

from catkin_pkg.changelog import CHANGELOG_FILENAME
from catkin_pkg.changelog_generator import (
    generate_version_headline,
    get_version_section_match,
    prepend_version_content,
    version_from_tag,
)
from catkin_pkg.package_version import get_forthcoming_label, rename_section
from docutils.utils import SystemMessage

from . import SummarizedEntry

_FIRST_VERSION_SECTION_RE = re.compile(r"^[^\n]+\r?\n-+\r?$", flags=re.MULTILINE)


def _format_section_content(summaries: list[SummarizedEntry]) -> str:
    """Format bullet items and contributors for a changelog section."""
    if not summaries:
        return ""
    lines = [f"* {s.summary}" for s in summaries]
    contributors = sorted({s.author for s in summaries if s.author})
    if contributors:
        lines.append(f"* Contributors: {', '.join(contributors)}")
    return "\n".join(lines)


def _find_forthcoming_match(data: str) -> re.Match[str] | None:
    """Find an existing Forthcoming (or '<ver> (forthcoming)') section header."""
    match = get_version_section_match(data, None)
    if match is not None:
        return match
    try:
        label = get_forthcoming_label(data)
    except (RuntimeError, SystemMessage):
        return None
    if not label:
        return None
    return get_version_section_match(data, label)


def _insert_new_section(
    data: str,
    block: str,
    previous_tag: str | None,
) -> str:
    """Insert a new section block above the previous version or below the header."""
    match = None
    if previous_tag:
        last_version = version_from_tag(previous_tag)
        match = get_version_section_match(data, last_version)

    if match is None:
        match = _FIRST_VERSION_SECTION_RE.search(data)

    if match is not None:
        return data[: match.start()] + block + data[match.start() :]

    prefix = data.rstrip("\n")
    if prefix:
        return f"{prefix}\n\n{block.rstrip()}\n"
    return f"{block.rstrip()}\n"


class ChangelogUpdater:
    """Handles the updating and formatting of CHANGELOG.rst files."""

    def __init__(self, base_path: str | os.PathLike[str], version: str | None = None):
        self.base_path = os.fspath(base_path)
        self.version = version

    def _changelog_path(self, pkg_path: str) -> str:
        return os.path.join(self.base_path, pkg_path, CHANGELOG_FILENAME)

    def has_changelog(self, pkg_path: str) -> bool:
        return os.path.exists(self._changelog_path(pkg_path))

    def update_package_changelog(
        self,
        pkg_path: str,
        summaries: list[SummarizedEntry],
        previous_tag: str | None,
    ) -> None:
        if not self.has_changelog(pkg_path):
            print(self._changelog_path(pkg_path))
            print(
                f"Skipping {pkg_path} because it does not have a {CHANGELOG_FILENAME}"
            )
            return

        if len(summaries) == 0:
            print(f"Skipping {pkg_path} because no recent changes affected it")
            return

        changelog_path = self._changelog_path(pkg_path)
        with open(changelog_path, encoding="utf-8") as f:
            data = f.read()

        today = (
            datetime.datetime.now(tz=datetime.timezone.utc)
            .astimezone()
            .date()
            .strftime("%Y-%m-%d")
        )
        content = _format_section_content(summaries)

        updated_data: str | None = None
        if self.version is None:
            forthcoming_match = _find_forthcoming_match(data)
            if forthcoming_match is not None:
                updated_data = prepend_version_content(
                    data, forthcoming_match.group(1), content
                )
        else:
            existing_ver_match = get_version_section_match(data, self.version)
            if existing_ver_match is not None:
                updated_data = prepend_version_content(data, self.version, content)
            else:
                forthcoming_match = _find_forthcoming_match(data)
                if forthcoming_match is not None:
                    old_label = forthcoming_match.group(1)
                    new_label = f"{self.version} ({today})"
                    promoted = rename_section(data, old_label, new_label)
                    updated_data = prepend_version_content(
                        promoted, self.version, content
                    )

        if updated_data is None:
            headline = generate_version_headline(self.version, today).rstrip("\n")
            new_text = f"{headline}\n{content}\n\n"
            updated_data = _insert_new_section(data, new_text, previous_tag)

        with open(changelog_path, "w", encoding="utf-8") as f:
            f.write(updated_data)

        print(f"Updated {changelog_path}")
