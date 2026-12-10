"""Command-line interface for chainglog."""

from __future__ import annotations

import argparse
import logging
import sys

from . import (
    DEFAULT_MODEL,
    VCS,
    ChainglogError,
    NoChangesError,
    PackageUpdateStatus,
    apply_changelog_updates,
    plan_changelog_updates,
    summarize_changes,
)


def cmd_show(args: argparse.Namespace) -> None:
    """Executes the 'show' command."""
    vcs = VCS(args.path)
    repo_changes = vcs.inspect_changes(from_tag=args.from_tag)

    if repo_changes.previous_tag:
        print(f"Previous tag: {repo_changes.previous_tag}")
    else:
        print("Previous tag: None")

    if not repo_changes.all_commits:
        print("No changes found since the last tag.")
        return

    pkg_paths = [p.path for p in repo_changes.packages]
    for entry in repo_changes.all_commits:
        headline = entry.msg.splitlines()[0] if entry.msg else ""
        authors = vcs.get_entry_authors(entry)
        author_label = ", ".join(authors) if authors else entry.author
        print(f"\nCommit: {headline}")
        print(f"Author: {author_label}")
        affected_pkgs = [pkg for pkg in pkg_paths if entry.affects_path(pkg)]
        if affected_pkgs:
            print("Affected packages:")
            for pkg in affected_pkgs:
                print(f"  - {pkg}")
        else:
            print("Affected packages: None")

    if not repo_changes.has_changes:
        print("\nNo changes affect any ROS package.")


def cmd_update(args: argparse.Namespace) -> None:
    """Executes the 'update' command."""
    vcs = VCS(args.path)
    repo_changes = vcs.inspect_changes(from_tag=args.from_tag)
    if not repo_changes.has_changes:
        since_label = (
            f"tag '{repo_changes.previous_tag}'"
            if repo_changes.previous_tag
            else "the beginning of history"
        )
        raise NoChangesError(
            f"No changes found in any ROS package since {since_label}."
        )

    # This is a slow import
    from .ai import AI

    ai = AI(model=args.model)
    summaries = summarize_changes(repo_changes, ai, vcs)
    plan = plan_changelog_updates(
        repo_changes,
        summaries,
        version=args.version,
        create_missing=args.create_missing,
    )
    result = plan if args.dry_run else apply_changelog_updates(plan)

    action = "Would update" if args.dry_run else "Updated"
    for update in result.package_updates:
        if update.status is PackageUpdateStatus.SKIPPED_MISSING_CHANGELOG:
            print(f"Skipped {update.package.path} (missing CHANGELOG.rst)")
        elif update.status is PackageUpdateStatus.ALREADY_PRESENT:
            print(f"Unchanged {update.changelog_path} (section already exists)")
        elif update.status is PackageUpdateStatus.EMPTY_SECTION:
            print(f"{action} {update.changelog_path} (empty section)")
        elif update.status is PackageUpdateStatus.UPDATED:
            print(f"{action} {update.changelog_path}")
        if args.dry_run and update.diff:
            print(update.diff)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate changelog entries for ROS packages using Gemini."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    show_parser = subparsers.add_parser(
        "show", help="Show changes and affected packages without modifying files."
    )
    show_parser.add_argument("path", help="Path to the repository")
    show_parser.add_argument(
        "--from-tag",
        help="Optional baseline tag override (defaults to the most recent tag).",
    )

    update_parser = subparsers.add_parser(
        "update", help="Update CHANGELOG.rst files using AI summaries."
    )
    update_parser.add_argument("path", help="Path to the repository")
    update_parser.add_argument(
        "-v",
        "--version",
        help="(optional) Version to put in the changelog. The changelog will say forthcoming if unspecified.",
    )
    update_parser.add_argument(
        "--from-tag",
        help="Optional baseline tag override (defaults to the most recent tag).",
    )
    update_parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Gemini model to use (default: {DEFAULT_MODEL}).",
    )
    update_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute and print diffs without writing CHANGELOG.rst files.",
    )
    update_parser.add_argument(
        "--create-missing",
        action="store_true",
        help="Create CHANGELOG.rst files for packages that do not yet have one.",
    )
    update_parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress per-commit prompt/summary output.",
    )

    args = parser.parse_args()
    logging.basicConfig(format="%(message)s")
    logging.getLogger(__package__).setLevel(
        logging.WARNING if getattr(args, "quiet", False) else logging.INFO
    )

    try:
        if args.command == "show":
            cmd_show(args)
        elif args.command == "update":
            cmd_update(args)
    except ChainglogError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
