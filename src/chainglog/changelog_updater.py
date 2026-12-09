"""CHANGELOG.rst formatting and update logic."""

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


def _prepend_under_match(data: str, match: re.Match[str], content: str) -> str:
    """Insert bullet content directly under a matched section header."""
    headline = match.group(1)
    underline = match.group(3)
    body = content.rstrip()
    if body:
        body += "\n"
    replacement = f"{headline}\n{underline}\n{body}"
    return data[: match.start()] + replacement + data[match.end() :]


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


def render_updated_changelog(
    existing_data: str,
    summaries: list[SummarizedEntry],
    previous_tag: str | None,
    version: str | None = None,
    date_str: str | None = None,
) -> tuple[str, str]:
    """Compute updated CHANGELOG.rst contents and status without writing disk.

    Returns ``(updated_content, status)`` where status is one of:
    ``"updated"``, ``"empty_section"``, or ``"already_present"``.
    """
    date_value = date_str or datetime.datetime.now(
        tz=datetime.timezone.utc
    ).astimezone().date().strftime("%Y-%m-%d")
    content = _format_section_content(summaries)

    if version is None:
        forthcoming_match = _find_forthcoming_match(existing_data)
        if forthcoming_match is not None:
            if not summaries:
                return existing_data, "already_present"
            return _prepend_under_match(
                existing_data, forthcoming_match, content
            ), "updated"
    else:
        existing_ver_match = get_version_section_match(existing_data, version)
        if existing_ver_match is not None:
            if not summaries:
                return existing_data, "already_present"
            updated = prepend_version_content(existing_data, version, content)
            assert updated is not None
            return updated, "updated"

        forthcoming_match = _find_forthcoming_match(existing_data)
        if forthcoming_match is not None:
            old_label = forthcoming_match.group(1)
            new_label = f"{version} ({date_value})"
            updated = rename_section(existing_data, old_label, new_label)
            if summaries:
                pre = prepend_version_content(updated, version, content)
                assert pre is not None
                return pre, "updated"
            return updated, "empty_section"

    headline = generate_version_headline(version, date_value).rstrip("\n")
    if content:
        block = f"{headline}\n{content}\n\n"
        status = "updated"
    else:
        block = f"{headline}\n\n"
        status = "empty_section"

    updated = _insert_new_section(existing_data, block, previous_tag)
    return updated, status


class ChangelogUpdater:
    """Handles the updating and formatting of CHANGELOG.rst files."""

    def __init__(
        self,
        base_path: str | os.PathLike[str],
        version: str | None = None,
        date: str | None = None,
    ):
        self.base_path = os.fspath(base_path)
        self.version = version
        self.date = date or datetime.datetime.now(
            tz=datetime.timezone.utc
        ).astimezone().date().strftime("%Y-%m-%d")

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

        changelog_path = self._changelog_path(pkg_path)
        with open(changelog_path, encoding="utf-8") as f:
            data = f.read()

        updated_data, status = render_updated_changelog(
            data,
            summaries=summaries,
            previous_tag=previous_tag,
            version=self.version,
            date_str=self.date,
        )
        if updated_data == data:
            print(f"Unchanged {changelog_path} ({status})")
            return

        with open(changelog_path, "w", encoding="utf-8") as f:
            f.write(updated_data)

        if status == "empty_section":
            print(f"Updated {changelog_path} (empty section)")
        else:
            print(f"Updated {changelog_path}")
