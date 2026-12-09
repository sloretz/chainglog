"""CHANGELOG.rst planning, formatting, and file updates."""

from __future__ import annotations

import datetime
import difflib
import os
import re

from catkin_pkg.changelog import CHANGELOG_FILENAME
from catkin_pkg.changelog_generator import (
    generate_package_headline,
    generate_version_headline,
    get_version_section_match,
    prepend_version_content,
    version_from_tag,
)
from catkin_pkg.package_version import get_forthcoming_label, rename_section
from docutils.utils import SystemMessage

from .models import PackageChangelogUpdate, PackageInfo, SummarizedEntry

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
    """Handles planning, formatting, and writing CHANGELOG.rst files."""

    def __init__(
        self,
        base_path: str | os.PathLike[str],
        version: str | None = None,
        date: str | None = None,
        create_missing: bool = False,
        verbose: bool = True,
    ):
        self.base_path = os.fspath(base_path)
        self.version = version
        self.date = date or datetime.datetime.now(
            tz=datetime.timezone.utc
        ).astimezone().date().strftime("%Y-%m-%d")
        self.create_missing = create_missing
        self.verbose = verbose

    def _changelog_path(self, pkg_path: str) -> str:
        return os.path.normpath(
            os.path.join(self.base_path, pkg_path, CHANGELOG_FILENAME)
        )

    def has_changelog(self, pkg_path: str) -> bool:
        return os.path.exists(self._changelog_path(pkg_path))

    def plan_package_update(
        self,
        package: PackageInfo,
        summaries: list[SummarizedEntry],
        previous_tag: str | None,
    ) -> PackageChangelogUpdate:
        """Compute the proposed CHANGELOG.rst update and diff for one package."""
        changelog_path = package.changelog_path
        if not os.path.exists(changelog_path) and not self.create_missing:
            return PackageChangelogUpdate(
                package=package,
                changelog_path=changelog_path,
                summaries=summaries,
                status="skipped_missing_changelog",
                original_content="",
                updated_content="",
                diff="",
            )

        if os.path.exists(changelog_path):
            with open(changelog_path, "r", encoding="utf-8") as f:
                original_content = f.read()
            base_content = original_content
        else:
            original_content = ""
            base_content = generate_package_headline(package.name)

        updated_content, status = render_updated_changelog(
            base_content,
            summaries=summaries,
            previous_tag=previous_tag,
            version=self.version,
            date_str=self.date,
        )

        rel_path = os.path.normpath(os.path.join(package.path, CHANGELOG_FILENAME))
        diff = "".join(
            difflib.unified_diff(
                original_content.splitlines(keepends=True),
                updated_content.splitlines(keepends=True),
                fromfile=f"a/{rel_path}",
                tofile=f"b/{rel_path}",
            )
        )
        return PackageChangelogUpdate(
            package=package,
            changelog_path=changelog_path,
            summaries=summaries,
            status=status,
            original_content=original_content,
            updated_content=updated_content,
            diff=diff,
        )

    def update_package_changelog(
        self,
        pkg_path: str,
        summaries: list[SummarizedEntry],
        previous_tag: str | None,
        package_name: str | None = None,
    ) -> PackageChangelogUpdate:
        """Plan and write the CHANGELOG.rst update for a single package path."""
        changelog_path = self._changelog_path(pkg_path)
        pkg_info = PackageInfo(
            name=package_name
            or os.path.basename(
                os.path.abspath(os.path.join(self.base_path, pkg_path))
            ),
            path=pkg_path,
            version="",
            changelog_path=changelog_path,
            has_changelog=os.path.exists(changelog_path),
        )
        plan = self.plan_package_update(pkg_info, summaries, previous_tag)
        if plan.status == "skipped_missing_changelog":
            if self.verbose:
                print(changelog_path)
                print(
                    f"Skipping {pkg_path} because it does not have a {CHANGELOG_FILENAME}"
                )
            return plan

        if plan.changed:
            os.makedirs(os.path.dirname(changelog_path), exist_ok=True)
            with open(changelog_path, "w", encoding="utf-8") as f:
                f.write(plan.updated_content)
            if self.verbose:
                print(f"Updated {changelog_path}")
        elif self.verbose:
            print(f"Unchanged {changelog_path} ({plan.status})")
        return plan
