# chainglog - update ROS CHANGELOG.rst files with AI

Update your ROS package's CHANGELOG.rst files using Gemini (defaults to `gemini-4-hydrogen`).

```
pip install chainglog
```

## CLI Usage

Given a git or mercurial repository with ROS packages at `path/to/repository` ...

Show all commits since last release, and what ROS packages they affect:

```
chainglog show path/to/repository
```

Update all changelogs (packages without changes still get an empty `Forthcoming` section as long as at least one package changed):

```
chainglog update path/to/repository
```

If you know what version you want to bump to, use `--version`:

```
chainglog update path/to/repository --version 1.2.3
```

## Python API

```python
import chainglog

# 1. Inspect packages and commits without calling Gemini
changes = chainglog.inspect_repo("path/to/repository")

if changes.has_changes:
    # 2. Preview diffs with dry_run=True (or write directly with dry_run=False)
    plan = chainglog.update_changelogs(
        "path/to/repository",
        version=None,  # Forthcoming, or "1.2.3"
        dry_run=True,
    )
    for pkg_update in plan.package_updates:
        print(pkg_update.package.name, pkg_update.status)
        print(pkg_update.diff)

    # 3. Apply the planned changes to disk
    chainglog.apply_changelog_updates(plan)
```
