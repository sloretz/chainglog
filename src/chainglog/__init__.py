"""Generate and update ROS package CHANGELOG.rst files using Gemini."""

from __future__ import annotations

import datetime
import os
from collections.abc import Callable
from dataclasses import replace

from catkin_pkg.changelog_generator_vcs import LogEntry

from .ai import AI, DEFAULT_MODEL
from .changelog_updater import ChangelogUpdater, render_updated_changelog
from .models import (
    ChainglogError,
    ChangelogUpdateResult,
    MissingApiKeyError,
    NoChangesError,
    PackageChangelogUpdate,
    PackageInfo,
    RepoChanges,
    SummarizedEntry,
)
from .vcs import VCS

__all__ = [
    "AI",
    "DEFAULT_MODEL",
    "VCS",
    "ChainglogError",
    "ChangelogUpdateResult",
    "ChangelogUpdater",
    "MissingApiKeyError",
    "NoChangesError",
    "PackageChangelogUpdate",
    "PackageInfo",
    "RepoChanges",
    "SummarizedEntry",
    "apply_changelog_updates",
    "inspect_repo",
    "plan_changelog_updates",
    "render_updated_changelog",
    "summarize_changes",
    "update_changelogs",
]


def inspect_repo(
    path: str | os.PathLike[str],
    *,
    from_tag: str | None = None,
    skip_merges: bool = False,
    only_merges: bool = False,
) -> RepoChanges:
    """Inspect a repository for ROS packages and commits affecting them since the last tag."""
    vcs = VCS(path)
    return vcs.inspect_changes(
        from_tag=from_tag,
        skip_merges=skip_merges,
        only_merges=only_merges,
    )


def summarize_changes(
    repo_changes: RepoChanges,
    *,
    ai: AI | None = None,
    model: str = DEFAULT_MODEL,
    api_key: str | None = None,
    vcs: VCS | None = None,
    on_progress: Callable[[int, int, LogEntry, str], None] | None = None,
    verbose: bool = False,
) -> list[SummarizedEntry]:
    """Summarize commits affecting at least one ROS package using Gemini."""
    if not repo_changes.has_changes:
        return []
    vcs_client = vcs or VCS(repo_changes.repo_path)
    ai_client = ai or AI(api_key=api_key, model=model, verbose=verbose)
    return ai_client.summarize_commits(
        repo_changes.relevant_commits,
        vcs_client,
        on_progress=on_progress,
    )


def plan_changelog_updates(
    repo_changes: RepoChanges,
    summaries: list[SummarizedEntry],
    *,
    version: str | None = None,
    date: str | None = None,
    model: str = DEFAULT_MODEL,
    create_missing: bool = False,
) -> ChangelogUpdateResult:
    """Compute proposed CHANGELOG.rst updates (including empty sections) without writing disk."""
    date_value = date or datetime.datetime.now(
        tz=datetime.timezone.utc
    ).astimezone().date().strftime("%Y-%m-%d")

    if not repo_changes.has_changes:
        no_change_updates: list[PackageChangelogUpdate] = []
        for pkg in repo_changes.packages:
            original = ""
            if pkg.has_changelog:
                with open(pkg.changelog_path, "r", encoding="utf-8") as f:
                    original = f.read()
            no_change_updates.append(
                PackageChangelogUpdate(
                    package=pkg,
                    changelog_path=pkg.changelog_path,
                    summaries=[],
                    status="no_changes",
                    original_content=original,
                    updated_content=original,
                    diff="",
                )
            )
        return ChangelogUpdateResult(
            repo_path=repo_changes.repo_path,
            previous_tag=repo_changes.previous_tag,
            target_version=version,
            date=date_value,
            model=model,
            packages=repo_changes.packages,
            total_commits=len(repo_changes.all_commits),
            relevant_commits=[],
            summaries=[],
            package_updates=no_change_updates,
            has_changes=False,
            applied=False,
        )

    updater = ChangelogUpdater(
        repo_changes.repo_path,
        version=version,
        date=date_value,
        create_missing=create_missing,
        verbose=False,
    )
    package_updates: list[PackageChangelogUpdate] = []
    for pkg in repo_changes.packages:
        pkg_summaries = [se for se in summaries if se.affects_ros_package(pkg.path)]
        package_updates.append(
            updater.plan_package_update(pkg, pkg_summaries, repo_changes.previous_tag)
        )

    return ChangelogUpdateResult(
        repo_path=repo_changes.repo_path,
        previous_tag=repo_changes.previous_tag,
        target_version=version,
        date=date_value,
        model=model,
        packages=repo_changes.packages,
        total_commits=len(repo_changes.all_commits),
        relevant_commits=repo_changes.relevant_commits,
        summaries=summaries,
        package_updates=package_updates,
        has_changes=True,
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


def update_changelogs(
    path: str | os.PathLike[str],
    *,
    version: str | None = None,
    from_tag: str | None = None,
    model: str = DEFAULT_MODEL,
    api_key: str | None = None,
    date: str | None = None,
    dry_run: bool = False,
    create_missing: bool = False,
    error_on_no_changes: bool = False,
    skip_merges: bool = False,
    only_merges: bool = False,
    on_progress: Callable[[int, int, LogEntry, str], None] | None = None,
    verbose: bool = False,
) -> ChangelogUpdateResult:
    """Inspect a ROS repo, summarize package changes, and update CHANGELOG.rst files.

    When at least one commit affects a ROS package, packages without changes receive
    an empty Forthcoming or version section (matching ``catkin_generate_changelog``).
    When no commits affect any ROS package, no files are modified (or
    :class:`NoChangesError` is raised if ``error_on_no_changes=True``).
    """
    vcs = VCS(path)
    repo_changes = vcs.inspect_changes(
        from_tag=from_tag,
        skip_merges=skip_merges,
        only_merges=only_merges,
    )

    if not repo_changes.has_changes:
        if error_on_no_changes:
            since_label = (
                f"tag '{repo_changes.previous_tag}'"
                if repo_changes.previous_tag
                else "the beginning of history"
            )
            raise NoChangesError(
                f"No changes found in any ROS package since {since_label}."
            )
        return plan_changelog_updates(
            repo_changes,
            [],
            version=version,
            date=date,
            model=model,
            create_missing=create_missing,
        )

    ai_client = AI(api_key=api_key, model=model, verbose=verbose)
    summaries = summarize_changes(
        repo_changes,
        ai=ai_client,
        vcs=vcs,
        on_progress=on_progress,
        verbose=verbose,
    )
    plan = plan_changelog_updates(
        repo_changes,
        summaries,
        version=version,
        date=date,
        model=ai_client.model,
        create_missing=create_missing,
    )
    if dry_run:
        return plan
    return apply_changelog_updates(plan)
