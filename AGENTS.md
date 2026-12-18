# AGENTS.md

> [!IMPORTANT]
> Don't be afraid to change this file or the program's architecture.
> Challenge solutions that feel heavy, overcomplicated, or outdated.

> [!IMPORTANT]
> NEVER PUSH to origin/master.
> Create branches and use gh tool to create PRs.
> Closing PRs are only  way that agent is alowed to add changes to master.
> Prefer amending a few commits over creating many with similar names.
> In terms of amend, prefer --no-edit.

## Project Overview

A terminal dashboard for Gerrit reviews. It uses Python 3.12+, Rich for the
TUI, and SSH for Gerrit queries. See `gcd/core/gerrit.py` for the query commands.

Two config files (XDG locations, resolved by `gcd/core/paths.py`):
- `~/.config/gcd/config.toml` — app settings (read-only at runtime, managed by `config.py::AppConfig`)
- `~/.local/share/gcd/changes.json` — tracked changes (managed by `changes.py::Changes`, mutated
through the TUI. Manual editing works as a fallback.

Cache lives in `~/.cache/gcd/`, logs in `~/.local/state/gcd/log/`. Tests isolate
these via an autouse fixture in `tests/conftest.py` — never let tests touch real `$HOME`.

Both files are watched via mtime polling; external edits auto-reload.

## Project Management (`pm/` worktree)

`pm/` is a Git worktree on the orphan `pm` branch. The `master` branch ignores
`pm/`. The `pm` branch tracks the specs and notes.

- Put feature specs in `pm/spec/features/`. See `pm/spec/README.md` for feature
  IDs and spec layout. If the guide is missing, use `pm/FEATURES.md` and the
  existing feature folders as examples.
- Notes and scratch thinking go in `pm/notes/`.
- Commit spec changes on the `pm` branch (from inside `pm/`), not on feature branches.
- Never `git add -f` anything under `pm/`. Never `rm -rf pm/`.

Before you implement a feature, read its `spec.md` and `test-cases.md`. If a
parent EPIC spec exists, read it too. Resolve questions about the core design
with the user before you write code. If implementation shows that a requirement
must change, update `spec.md`.

For each new feature, add an entry to `pm/FEATURES.md` and link to its `spec.md`.

## Commands

```bash
uv sync
uv sync --dev
uv run ruff check . --fix && uv run ruff format .
uv run pytest
uv run gcd
uv run gcd --init  # generate example config
```

## Code Conventions

Ruff enforces formatting and most style rules — run it and trust it. Beyond that:

- Group imports in this order: standard library, third-party, local. Relative
  imports are permitted within the same package.
- Type hints on all function signatures; PEP 604 unions (`str | None`).
- `@dataclass` for data structures, `Protocol` for structural typing.
- Catch specific exceptions with contextful messages
  (`f"Change '{commit_hash}' has no host"`). Validate early.
- Threading: `threading.Lock` for shared state, `queue.Queue` for message passing,
  `AtomicCounter` for counters.
- Logging via `logs.py` (`app_logger()`, `ssh_logger()`), levels INFO/WARNING/ERROR,
  files under configured `log_dir`.

Match existing patterns in the codebase for UI (Rich), file I/O, and naming.
