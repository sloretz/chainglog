"""Generate and update ROS package CHANGELOG.rst files using Gemini."""

from __future__ import annotations

import datetime
import logging
import os
from dataclasses import replace

from catkin_pkg.changelog_generator import filter_package_changes
from catkin_pkg.changelog_generator_vcs import Tag

from .ai import AI, DEFAULT_MODEL
from .changelog_updater import plan_package_update
from .models import (
    ChainglogError,
    ChangelogUpdateResult,
    MissingApiKeyError,
    NoChangesError,
    PackageChangelogUpdate,
    PackageInfo,
    PackageUpdateStatus,
    RepoChanges,
    SummarizedEntry,
)
from .vcs import VCS

logging.getLogger(__name__).addHandler(logging.NullHandler())

__all__ = [
    "AI",
    "DEFAULT_MODEL",
    "VCS",
    "ChainglogError",
    "ChangelogUpdateResult",
    "MissingApiKeyError",
    "NoChangesError",
    "PackageChangelogUpdate",
    "PackageInfo",
    "PackageUpdateStatus",
    "RepoChanges",
    "SummarizedEntry",
    "apply_changelog_updates",
    "plan_changelog_updates",
    "summarize_changes",
]


def summarize_changes(
    repo_changes: RepoChanges,
    ai: AI,
    vcs: VCS,
) -> list[SummarizedEntry]:
    """Summarize commits affecting at least one ROS package using Gemini."""
    summaries: list[SummarizedEntry] = []
    for entry in repo_changes.relevant_commits:
        linked_msg = vcs.format_log_message(entry.msg)
        summary = ai.summarize_commit(linked_msg)
        authors = vcs.get_entry_authors(entry)
        summaries.append(SummarizedEntry(entry=entry, summary=summary, authors=authors))
    return summaries


def plan_changelog_updates(
    repo_changes: RepoChanges,
    summaries: list[SummarizedEntry],
    *,
    version: str | None = None,
    date: str | None = None,
    create_missing: bool = False,
) -> ChangelogUpdateResult:
    """Compute proposed CHANGELOG.rst updates without writing to disk."""
    if not repo_changes.has_changes:
        since_label = (
            f"tag '{repo_changes.previous_tag}'"
            if repo_changes.previous_tag
            else "the beginning of history"
        )
        raise NoChangesError(
            f"No changes found in any ROS package since {since_label}."
        )

    date_value = date or datetime.datetime.now(
        tz=datetime.timezone.utc
    ).astimezone().date().strftime("%Y-%m-%d")

    key = Tag(None)
    tag2summaries = {key: summaries}
    package_updates: list[PackageChangelogUpdate] = []
    for pkg in repo_changes.packages:
        pkg_summaries = filter_package_changes(tag2summaries, pkg.path)[key]
        package_updates.append(
            plan_package_update(
                pkg,
                pkg_summaries,
                repo_changes.previous_tag,
                version=version,
                date=date_value,
                create_missing=create_missing,
            )
        )

    return ChangelogUpdateResult(
        repo_path=repo_changes.repo_path,
        previous_tag=repo_changes.previous_tag,
        target_version=version,
        date=date_value,
        packages=repo_changes.packages,
        total_commits=len(repo_changes.all_commits),
        relevant_commits=repo_changes.relevant_commits,
        summaries=summaries,
        package_updates=package_updates,
        applied=False,
    )


def apply_changelog_updates(plan: ChangelogUpdateResult) -> ChangelogUpdateResult:
    """Write all planned CHANGELOG.rst changes to disk and return the updated result."""
    for update in plan.package_updates:
        if update.changed:
            os.makedirs(os.path.dirname(update.changelog_path), exist_ok=True)
            with open(update.changelog_path, "w", encoding="utf-8") as f:
                f.write(update.updated_content)
    return replace(plan, applied=True)
