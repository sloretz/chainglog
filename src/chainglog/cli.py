"""Command-line interface for chainglog."""

from __future__ import annotations

import argparse
import sys

from . import SummarizedEntry
from .ai import DEFAULT_MODEL
from .changelog_updater import ChangelogUpdater
from .vcs import VCS


def cmd_show(args: argparse.Namespace) -> None:
    """Executes the 'show' command."""
    vcs = VCS(args.path)
    previous_tag, log_entries = vcs.get_recent_changes(from_tag=args.from_tag)
    ros_package_paths = vcs.get_ros_package_paths()

    if previous_tag:
        print(f"Previous tag: {previous_tag}")
    else:
        print("Previous tag: None")

    if not log_entries:
        print("No changes found since the last tag.")
        return

    any_pkg_affected = False
    for entry in log_entries:
        print(f"\nCommit: {entry.msg.splitlines()[0]}")
        print(f"Author: {entry.author}")
        affected_pkgs = [pkg for pkg in ros_package_paths if entry.affects_path(pkg)]

        if affected_pkgs:
            any_pkg_affected = True
            print("Affected packages:")
            for pkg in affected_pkgs:
                print(f"  - {pkg}")
        else:
            print("Affected packages: None")

    if not any_pkg_affected:
        print("\nNo changes affect any ROS package.")


def cmd_update(args: argparse.Namespace) -> None:
    """Executes the 'update' command."""
    # This is a slow import
    from .ai import AI

    vcs = VCS(args.path)
    previous_tag, log_entries = vcs.get_recent_changes(from_tag=args.from_tag)
    ros_package_paths = vcs.get_ros_package_paths()

    relevant_entries = [
        entry
        for entry in log_entries
        if any(entry.affects_path(pkg) for pkg in ros_package_paths)
    ]
    if not relevant_entries:
        since_label = (
            f"tag '{previous_tag}'" if previous_tag else "the beginning of history"
        )
        msg = f"No changes found in any ROS package since {since_label}."
        if args.error_on_no_changes:
            print(f"Error: {msg}", file=sys.stderr)
            sys.exit(1)
        print(f"{msg} Nothing updated.")
        return

    ai_client = AI(model=args.model)
    updater = ChangelogUpdater(args.path, args.version)

    # Generate AI summaries only for commits affecting at least one package
    summaries: list[SummarizedEntry] = []
    for entry in relevant_entries:
        linked_msg = vcs.format_log_message(entry.msg)
        summary = ai_client.summarize_commit(linked_msg)
        summaries.append(SummarizedEntry(entry=entry, summary=summary))

    for pkg_path in ros_package_paths:
        subset = [se for se in summaries if se.affects_ros_package(pkg_path)]
        updater.update_package_changelog(pkg_path, subset, previous_tag)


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
        "--error-on-no-changes",
        action="store_true",
        help="Exit with an error if no commits affect any ROS package.",
    )

    args = parser.parse_args()

    if args.command == "show":
        cmd_show(args)
    elif args.command == "update":
        cmd_update(args)


if __name__ == "__main__":
    main()
