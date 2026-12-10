# Gerrit Changes Dashboard

Are you tired with checking over several gerrit changes waiting for CI or
coworkers to approve your changes?

Terminal dashboard for monitoring Gerrit code review approvals, built with
[Rich](https://github.com/Textualize/rich).

## Features

- Live-updating table with configurable refresh interval
- Color-coded approval values (+2 bold green, +1 green, 0 dim, -1 yellow, -2 bold red)
- Clickable Gerrit change numbers (OSC 8 terminal hyperlinks)

## Installation

Python 3.12+. Install system-wide as a `uv` tool:

```bash
uv tool install .
```

Re-install after pulling changes with `just install` (`uv tool install --reinstall .`).

For development, `uv sync --dev` and run with `uv run gcd`.

### Shell tab completion

In Zsh, run this after your shell's `compinit` setup:

```zsh
eval "$(gcd completion zsh)"
```

In Bash:

```bash
source <(gcd completion bash)
```

Add the same line to your shell's startup file to enable completion in new
sessions. The scripts complete commands, subcommands, and flags and can be
generated before configuring `gcd`.

## Usage

Generate an example config:

```bash
gcd --init
```

This creates `~/.config/gcd/config.toml` with example settings. Edit it to configure your Gerrit instances, email, and other preferences.

Then run the dashboard:

```bash
gcd
```

Or specify a custom config file:

```bash
gcd --config /path/to/custom/config.toml
```

### CI job counts

Add a MongoDB URI to the Gerrit instance that owns the CI reports:

```toml
[instance.artinfo]
# Add this to your existing instance settings:
ci_mongodb_uri = "mongodb://reports.example.com"
```

The **CI** column shows `passed/running/failed` for the current Gerrit patchset,
with passes in green and failures in red. Only the newest build of each job is
counted. A completed build with an `error` log entry counts as failed; a
completed build with a `success` entry and no `error` counts as passed. Counts
of 100 or more appear as `…`; the cell is blank when
CI data is unavailable. If no instance has a URI, the dashboard hides the column.

`gcd board` reads these counts from the live dashboard. `gcd board --reload`
queries MongoDB directly. Board JSON exposes `ci_passed_jobs`,
`ci_running_jobs`, and `ci_failed_jobs` as full counts, or `null` when unavailable.

### File locations

Files follow the XDG base directory spec (`$XDG_*_HOME` is honoured):

| File | Default location | Config key |
|---|---|---|
| config | `~/.config/gcd/config.toml` | `--config` |
| tracked changes | `~/.local/share/gcd/changes.json` | `changes_file` |
| SSH data cache | `~/.cache/gcd/cache.json` | `cache_file` |
| logs | `~/.local/state/gcd/log/` | `log_dir` |

Explicit relative paths in the config resolve against the config file's directory; `~` is expanded.

### CLI board

Print every change currently tracked by the TUI, using Gerrit data from the local
cache:

```bash
uv run gcd board
```

The default command makes no Gerrit or SSH requests. Refresh tracked changes and
save successful results back to the cache explicitly:

```bash
uv run gcd board --reload
```

Use `--json` with either mode for normalized machine-readable output:

```bash
uv run gcd board --json
uv run gcd board --reload --json
```

Each JSON record includes `comments` (saved dashboard comments and tags in board
order, or `[]` if there are none) and `approvals` (current patch-set votes as
`{label, value, by}` objects). By default votes come from the local cache;
`--reload` refreshes them from Gerrit.

List configured Gerrit instance names and SSH endpoints, with the default
marked. Use `board --help` to see all board subcommands:

```bash
uv run gcd board instances
uv run gcd board --help
```

Add one or more Gerrit changes to the TUI board:

```bash
uv run gcd board add 12345 staging:23456 :34567
```

A bare number must match exactly one configured instance. Use `instance:number`
to select a named instance or `:number` to select the default. The command
verifies all changes before saving and skips changes that are already tracked.
An open TUI picks up saved changes on its next reload.

Read all published comments visible to you on a Gerrit change, including inline
comments on older patch sets:

```bash
uv run gcd board comments staging:12345    # Named instance
uv run gcd board comments :12345 --json    # Default instance, JSON output
uv run gcd board comments 12345            # Search all configured instances
```

The change can be untracked. A bare number must match exactly one instance; if
it matches multiple instances, use an explicit selector. If an instance can't
be queried, use an explicit selector to avoid an incomplete lookup.

## Keyboard shortcuts

### Main Screen

| Key | Action |
|-----|--------|
| `r` | Refresh all changes from Gerrit |
| `q` | Quit application |
| `a` | Add a change by number and Gerrit instance |
| `f` | Query for open changes you own |
| `Space` | Open change management menu |
| `e` | Open editor submenu |

`f` sends one query to each Gerrit instance with a configured email address. It
skips work-in-progress (WIP) changes and adds only returned changes that the
dashboard does not already track for that instance.

### Space + [Key] - Change Management

| Keybind                 | Action                                    |
| ---------               | --------                                  |
| `Space` + `a` + `<idx>` | Run plugin activation handlers for the selected changes |
| `Space` + `w` + `<idx>` | Toggle waiting status                     |
| `Space` + `d` + `<idx>` | Toggle disabled status                    |
| `Space` + `x` + `<idx>` | Toggle deletion or manage deleted changes |
| `Space` + `o` + `<idx>` | Open change in web browser                |
| `Space` + `s` + `<idx>` | Copy Gerrit change numbers to the clipboard, separated by spaces |
| `Space` + `c` + `<idx>` | Manage comments on change                 |
| `Space` + `r`           | Open Gerrit review actions submenu        |


### e + [Key] - Editor Submenu

| Keybind | Action |
|---------|--------|
| `e` + `c` | Open TOML config file in external editor |
| `e` + `a` | Open JSON changes file in external editor (auto-reloads on save) |

### Space + r + [Key] - Gerrit Review Actions

| Keybind | Action |
|---------|--------|
| `Space` + `r` + `a` | Abandon selected change(s) |
| `Space` + `r` + `b` | Rebase selected change(s) |
| `Space` + `r` + `R` | Restore selected change(s) |
| `Space` + `r` + `c` | Set Code-Review score |
| `Space` + `r` + `m` | Set Automerge +1 |
| `Space` + `r` + `p` | Publish a one-line message |
| `Space` + `r` + `s` | Submit selected change(s) |

### Index Notation

Most change management commands accept flexible index notation:

- **Single**: `3` — change at index 3
- **Multiple**: `1,3,5` — changes at indices 1, 3, 5
- **Range**: `1-5` — changes 1 through 5 (inclusive)
- **Combined**: `1-2,5,7-9` — mix ranges and singles
- **All**: `a` — apply to all changes accepted by the current action, including publishing review messages

Whitespace is ignored in index notation (e.g., `1-3, 5, 7-9` is valid).

### Navigation & Input

| Key | Action |
|-----|--------|
| `Enter` | Confirm input and proceed |
| `ESC` | Cancel current action and return to main screen |
| `Backspace` | Delete last character in input field |


## How it works

The dashboard manages tracked Gerrit changes via SSH queries and stores them persistently:

```bash
# For each tracked change:
ssh -x -p <port> <host> gerrit query --format=json --current-patch-set change:<number>
```

## Terminal notes

Clickable links use OSC 8 hyperlink sequences. If running inside **tmux**, add
this to your `~/.tmux.conf`:

```
set -ga terminal-features ",*:hyperlinks"
```
