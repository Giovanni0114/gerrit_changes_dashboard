---
name: gcd
description: Use when the user asks about their Gerrit changes, reviews, approvals, votes (Code-Review, Verified), submittable or open changes, tracked changes, or mentions gcd / Gerrit Changes Dashboard / changes.json on instances like neo, artinfo, gerrit.
---

# gcd — Gerrit Changes Dashboard CLI

## Overview

`gcd` is installed on PATH. It has two non-interactive subcommands: `query` (a live Gerrit search over SSH) and `board` (the user's tracked changes). Always add `--json` and parse the output with `jq`. Table output prints **nothing** when there are no results.

**Never run bare `gcd` or `gcd --clear-cache`.** Either one opens the full-screen interactive TUI, which hangs a non-interactive shell.

## Quick Reference

| Need | Command |
|---|---|
| "Show my dashboard / board" | `gcd board --reload --json` includes dashboard comments, tags, and fresh votes. Join with `changes.json` on (number, instance) if you need TUI flags. Tell the user the TUI itself wasn't opened |
| Live search | `gcd query --instance NAME [filters] --json` |
| All instances | `gcd query --all-instances [filters] --json` |
| Tracked changes, fresh | `gcd board --reload --json` |
| Tracked changes, cached (no SSH) | `gcd board --json` |
| Clear cache | `rm -f` the cache file (see Files; same as `--clear-cache`), then `gcd board --reload --json` |
| Instance names | `grep '^\[instance\.' ~/.config/gcd/config.toml` |

Without `--instance`/`--all-instances`, `query` uses the **first** instance in the config.

### Query filters

| Flag | Gerrit operator | Meaning |
|---|---|---|
| `--mine` | `owner:<instance email>` | the user's own changes |
| `--owner EMAIL` | `owner:EMAIL` | |
| `--open` / `--submittable` | `is:open` / `is:submittable` | |
| `--project P` / `--hashtag H` | `project:P` / `hashtag:H` | |
| `--age 2d` | **`-age:2d`** | updated **within** the last 2d (the negation of Gerrit's `age:`) |
| `--mergedafter DD-MM-YYYY` | `mergedafter:YYYY-MM-DD` | input is day first |
| `--limit N` | `limit:N` | |

Filters combine with AND. Duration units: `s m h d w mon y`.

## Semantics to rely on

- **`board --reload` is fresh.** It queries Gerrit for every tracked change and updates their cache entries (it never drops any). Don't re-check it with `query`.
- **The exit code is 1 if any change or instance failed.** In JSON mode, failed items carry an `"error"` key; other results are still valid.
- **Board JSON record:** `number, instance, project, subject, owner, url, current_revision, current_patchset_number, submitted, abandoned, is_wip, comments, approvals[{label, value, by}]`. `comments` is a list of saved dashboard strings, including `#tags`, in board order. `approvals` contains current patch-set votes, cached unless `--reload` is used. Vote values are strings such as `"2"` and `"-1"`. "Submitted" means merged, and open means neither submitted nor abandoned.
- **Board JSON leaves out TUI flags** (`disabled`, `waiting`, `deleted`). Read them from `changes.json` when they matter. Absent flags mean false. "Active" means not `disabled` and not `deleted`.
- **Query JSON** is a flat array of raw Gerrit `query --format=json` change objects (the stats row is stripped) plus an `instance` key. It includes `number`, `lastUpdated` (epoch), `status`, `url`, `owner` and `currentPatchSet.approvals[{type, value, by}]`.
- **"Submittable" means Gerrit's `is:submittable`, so trust `--submittable`.** gcd can't show *why* a change isn't submittable. Say so, and point the user to the change URL.
- **Label names differ per instance.** For example, `Verified` on one server, `Verified-Zuul` plus `*-Verified` on another. Match on the label name containing `Verified`, and report which label you used.

## Files (XDG)

| File | Path |
|---|---|
| config | `~/.config/gcd/config.toml` |
| tracked changes | `~/.local/share/gcd/changes.json` |
| cache | `~/.cache/gcd/cache.json` |
| logs | `~/.local/state/gcd/log/{app,ssh,plugin}.log` |

`$XDG_*_HOME` overrides these defaults, and so do `changes_file`/`cache_file`/`log_dir` in the config. A relative path in the config resolves against the config's folder.

The CLI can't add or remove tracked changes, or vote, submit or rebase. Those actions belong to the TUI. Don't edit `changes.json` unless the user asks. It's a JSON **list** of entries `{"number": N, "instance": "name"}`, plus optional `waiting`/`disabled`/`deleted` booleans and `comments` (a list of strings).

## Common Mistakes

| Mistake | Fix |
|---|---|
| Running `gcd` alone to "show the dashboard" | Use `gcd board --reload --json` |
| Running `gcd --clear-cache` | Use `rm -f ~/.cache/gcd/cache.json` |
| Reading `--age` as Gerrit's `age:` (older than) | gcd's `--age` means "newer than" |
| Empty table output treated as unclear | Use `--json` and check for `[]` |
| A broad `query --all-instances --mine` to look up tracked changes | Use `board --reload --json` |
| Expecting `disabled` in board output | Join with `changes.json` on (number, instance) |
