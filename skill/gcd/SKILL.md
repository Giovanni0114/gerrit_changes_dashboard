---
name: gcd
description: Use when the user asks about their Gerrit changes, reviews, approvals, votes (Code-Review, Verified), submittable or open changes, tracked changes, or mentions gcd / Gerrit Changes Dashboard / changes.json on instances like neo, artinfo, gerrit.
---

# gcd — Gerrit Changes Dashboard CLI

## Overview

`gcd` is installed on PATH. Use `query` to search Gerrit, `board` to read tracked changes, and `add` to track changes. Add `--json` for scripts and parse the output with `jq`.

**Never run bare `gcd` or `gcd --clear-cache`.** Either one opens the full-screen interactive TUI, which hangs a non-interactive shell.

## Quick Reference

| Need | Command |
|---|---|
| "Show my dashboard / board" | `gcd board --json` includes dashboard comments, tags, tracking flags, and cached votes |
| Live search | `gcd query --instance NAME [filters] --json` |
| All instances | `gcd query --all-instances [filters] --json` |
| Tracked changes, fresh | `gcd board --reload --json` |
| Tracked changes, cached (no SSH) | `gcd board --json` |
| Clear cache | `rm -f` the cache file (see Files; same as `--clear-cache`), then `gcd board --reload --json` |
| Inspect configuration and instance names | `gcd board --config --json` |
| Read row 1 | `gcd board 1 --json` |
| Read published comments for row 1 | `gcd board 1 --comments --json` |
| Read comments for all patch sets | `gcd board 1 --comments-all --json` |
| Track a Gerrit change | `gcd add INSTANCE:NUMBER --json` |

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

- **Use cached board data by default.** Use `--reload` when the user asks for fresh data or the task requires current Gerrit state. Tell the user when results are cached.
- **`board --reload` is fresh.** It queries Gerrit for every tracked change and updates their cache entries (it never drops any). Don't re-check it with `query`.
- **The exit code is 1 if any change or instance failed.** In JSON mode, failed items carry an `"error"` key; other results are still valid.
- **Board JSON record:** `number, instance, project, subject, owner, url, current_revision, current_patchset_number, submitted, abandoned, is_wip, comments, approvals[{label, value, by}]`. `comments` is a list of saved dashboard strings, including `#tags`, in board order. `approvals` contains current patch-set votes, cached unless `--reload` is used. Vote values are strings such as `"2"` and `"-1"`. "Submitted" means merged, and open means neither submitted nor abandoned.
- **Board JSON includes `indices`, `disabled`, `waiting`, and `deleted`.** Only the running TUI assigns row indexes. Without a TUI, all `indices` lists are empty. With `--comments`, `gerrit_comments` contains current patch-set comments and review messages with the matching `Patch Set N:` prefix. Use `--comments-all` for all messages, including those without a patch-set prefix. `comments` still contains saved dashboard notes and tags.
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

Use the TUI to remove tracked changes, vote, submit, or rebase. `changes.json` contains a JSON list of entries `{"number": N, "instance": "name"}`, plus optional `waiting`/`disabled`/`deleted` booleans and `comments` (a list of strings).

## Common Mistakes

| Mistake | Fix |
|---|---|
| Running `gcd` alone to "show the dashboard" | Use `gcd board --json` |
| Running `gcd --clear-cache` | Use `rm -f ~/.cache/gcd/cache.json` |
| Reading `--age` as Gerrit's `age:` (older than) | gcd's `--age` means "newer than" |
| Empty table output treated as unclear | Use `--json` and check for `[]` |
| A broad `query --all-instances --mine` to look up tracked changes | Use `board --json`; add `--reload` only when fresh data is needed |
| Passing a Gerrit change number to `board` | Use the TUI index from `indices` |
