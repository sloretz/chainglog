"""Data models and exceptions for chainglog."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from catkin_pkg.changelog_generator_vcs import LogEntry

EXCLUDED_AUTHORS = frozenset({"mergify[bot]"})

_CO_AUTHOR_RE = re.compile(r"^\s*Co-authored-by:\s*(.+)$", re.MULTILINE | re.IGNORECASE)
_EMAIL_SUFFIX_RE = re.compile(r"\s*<[^>]*>\s*$")


def _clean_author_name(raw_name: str) -> str:
    without_email = _EMAIL_SUFFIX_RE.sub("", raw_name.strip())
    return without_email.strip().strip("\"'").strip()


def dedupe_authors(authors: list[str]) -> list[str]:
    """Return unique non-excluded author names preserving first-seen order."""
    seen: set[str] = set()
    result: list[str] = []
    for raw in authors:
        name = _clean_author_name(raw)
        if not name or name.casefold() in EXCLUDED_AUTHORS or name in seen:
            continue
        seen.add(name)
        result.append(name)
    return result


def parse_co_authors(message: str) -> list[str]:
    """Extract contributor names from ``Co-authored-by:`` commit trailers."""
    return [
        cleaned
        for match in _CO_AUTHOR_RE.finditer(message or "")
        if (cleaned := _clean_author_name(match.group(1)))
    ]


def extract_authors(author: str, message: str) -> list[str]:
    """Extract attributed author names from commit header and Co-authored-by trailers."""
    candidates = [author] if author else []
    candidates.extend(parse_co_authors(message))
    return dedupe_authors(candidates)


class ChainglogError(RuntimeError):
    """Base exception for chainglog errors."""


class NoChangesError(ChainglogError):
    """Raised when no changes affect any ROS package since the previous tag."""


class MissingApiKeyError(ChainglogError):
    """Raised when no Gemini API key can be resolved."""


@dataclass(frozen=True)
class PackageInfo:
    """Metadata about a discovered ROS package."""

    name: str
    path: str
    version: str
    changelog_path: str
    has_changelog: bool


@dataclass
class SummarizedEntry:
    """A VCS commit paired with its generated changelog summary line."""

    entry: LogEntry
    summary: str
    authors: list[str] | None = None

    def __post_init__(self) -> None:
        if self.authors is None:
            self.authors = extract_authors(self.entry.author, self.entry.msg)

    @property
    def author(self) -> str:
        return self.authors[0] if self.authors else ""

    @property
    def message(self) -> str:
        return self.entry.msg

    @property
    def headline(self) -> str:
        return self.entry.msg.splitlines()[0] if self.entry.msg else ""

    def affects_path(self, ros_package_path: str) -> bool:
        return self.entry.affects_path(ros_package_path)


@dataclass
class RepoChanges:
    """Repository packages and commits since the previous release tag."""

    repo_path: str
    previous_tag: str | None
    packages: list[PackageInfo]
    all_commits: list[LogEntry]
    relevant_commits: list[LogEntry]
    commits_by_package: dict[str, list[LogEntry]]

    @property
    def has_changes(self) -> bool:
        return bool(self.relevant_commits)

    @property
    def changed_packages(self) -> list[PackageInfo]:
        return [p for p in self.packages if self.commits_by_package.get(p.path)]

    @property
    def unchanged_packages(self) -> list[PackageInfo]:
        return [p for p in self.packages if not self.commits_by_package.get(p.path)]


class PackageUpdateStatus(Enum):
    """Outcome status for a single package's planned changelog update."""

    UPDATED = "updated"
    EMPTY_SECTION = "empty_section"
    ALREADY_PRESENT = "already_present"
    SKIPPED_MISSING_CHANGELOG = "skipped_missing_changelog"


@dataclass
class PackageChangelogUpdate:
    """Planned or applied changelog update for a single ROS package."""

    package: PackageInfo
    changelog_path: str
    summaries: list[SummarizedEntry]
    status: PackageUpdateStatus
    original_content: str
    updated_content: str
    diff: str

    @property
    def changed(self) -> bool:
        return self.original_content != self.updated_content

    @property
    def is_empty(self) -> bool:
        return len(self.summaries) == 0


@dataclass
class ChangelogUpdateResult:
    """Result of planning or applying changelog updates across a repository."""

    repo_path: str
    previous_tag: str | None
    target_version: str | None
    date: str
    packages: list[PackageInfo]
    total_commits: int
    relevant_commits: list[LogEntry]
    summaries: list[SummarizedEntry]
    package_updates: list[PackageChangelogUpdate]
    applied: bool

    @property
    def updated_files(self) -> list[str]:
        return [u.changelog_path for u in self.package_updates if u.changed]

    @property
    def changed_packages(self) -> list[PackageChangelogUpdate]:
        return [
            u for u in self.package_updates if u.status is PackageUpdateStatus.UPDATED
        ]

    @property
    def empty_section_packages(self) -> list[PackageChangelogUpdate]:
        return [
            u
            for u in self.package_updates
            if u.status is PackageUpdateStatus.EMPTY_SECTION
        ]

    @property
    def skipped_packages(self) -> list[PackageChangelogUpdate]:
        return [
            u
            for u in self.package_updates
            if u.status is PackageUpdateStatus.SKIPPED_MISSING_CHANGELOG
        ]
