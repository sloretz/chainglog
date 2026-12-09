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
vcs = chainglog.VCS("path/to/repository")
changes = vcs.inspect_changes()

if changes.has_changes:
    # 2. Summarize package changes using Gemini
    ai = chainglog.AI()
    summaries = chainglog.summarize_changes(changes, ai, vcs)

    # 3. Preview diffs without modifying files
    plan = chainglog.plan_changelog_updates(
        changes,
        summaries,
        version=None,  # Forthcoming, or "1.2.3"
    )
    for pkg_update in plan.package_updates:
        print(pkg_update.package.name, pkg_update.status.value)
        print(pkg_update.diff)

    # 4. Apply the planned changes to disk
    chainglog.apply_changelog_updates(plan)
```
