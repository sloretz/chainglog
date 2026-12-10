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

from .models import (
    PackageChangelogUpdate,
    PackageInfo,
    PackageUpdateStatus,
    SummarizedEntry,
)

_FIRST_VERSION_SECTION_RE = re.compile(r"^[^\n]+\r?\n-+\r?$", flags=re.MULTILINE)


def _format_section_content(summaries: list[SummarizedEntry]) -> str:
    """Format bullet items and contributors for a changelog section."""
    if not summaries:
        return ""
    lines = [f"* {s.summary}" for s in summaries]
    contributors = sorted(
        {author for s in summaries for author in (s.authors or []) if author}
    )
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


def _ensure_target_section(
    existing_data: str,
    previous_tag: str | None,
    version: str | None,
    date_value: str,
) -> tuple[str, str | None]:
    """Ensure the target changelog section exists and return `(text, section_label)`."""
    if (
        version is not None
        and get_version_section_match(existing_data, version) is not None
    ):
        return existing_data, version

    forthcoming_match = _find_forthcoming_match(existing_data)
    if forthcoming_match is not None:
        label = forthcoming_match.group(1)
        if version is not None:
            renamed = rename_section(existing_data, label, f"{version} ({date_value})")
            return renamed, version
        return existing_data, label

    headline = generate_version_headline(version, date_value).rstrip("\n")
    return _insert_new_section(existing_data, f"{headline}\n\n", previous_tag), version


def render_updated_changelog(
    existing_data: str,
    summaries: list[SummarizedEntry],
    previous_tag: str | None,
    version: str | None = None,
    date_str: str | None = None,
) -> str:
    """Compute updated CHANGELOG.rst contents without writing disk."""
    date_value = date_str or datetime.datetime.now(
        tz=datetime.timezone.utc
    ).astimezone().date().strftime("%Y-%m-%d")
    content = _format_section_content(summaries)
    data, section_label = _ensure_target_section(
        existing_data, previous_tag, version, date_value
    )
    if not content:
        return data
    updated = prepend_version_content(data, section_label, content)
    assert updated is not None
    return updated


def plan_package_update(
    package: PackageInfo,
    summaries: list[SummarizedEntry],
    previous_tag: str | None,
    *,
    version: str | None = None,
    date: str | None = None,
    create_missing: bool = False,
) -> PackageChangelogUpdate:
    """Compute the proposed CHANGELOG.rst update and diff for one package."""
    changelog_path = package.changelog_path
    if not os.path.exists(changelog_path) and not create_missing:
        return PackageChangelogUpdate(
            package=package,
            changelog_path=changelog_path,
            summaries=summaries,
            status=PackageUpdateStatus.SKIPPED_MISSING_CHANGELOG,
            original_content="",
            updated_content="",
            diff="",
        )

    if os.path.exists(changelog_path):
        with open(changelog_path, encoding="utf-8") as f:
            original_content = f.read()
        base_content = original_content
    else:
        original_content = ""
        base_content = generate_package_headline(package.name)

    updated_content = render_updated_changelog(
        base_content,
        summaries=summaries,
        previous_tag=previous_tag,
        version=version,
        date_str=date,
    )
    if updated_content == original_content:
        status = PackageUpdateStatus.ALREADY_PRESENT
    elif not summaries:
        status = PackageUpdateStatus.EMPTY_SECTION
    else:
        status = PackageUpdateStatus.UPDATED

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
