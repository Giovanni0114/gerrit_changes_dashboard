## Copy Gerrit change numbers from the dashboard

Press `Space` then `s` and select changes to copy their Gerrit change numbers
to the clipboard. A single space separates each number.

Full spec in `spec/features/035-copy-change-numbers/spec.md`.

---

## Generate shell completion for `gcd`

Run `gcd completion zsh` or `gcd completion bash` to print a Tab completion
script generated from the CLI parser.

Full spec in `spec/features/034-shell-completion/spec.md`.

---

## Show running CI jobs on the dashboard

Configure `ci_mongodb_uri` for a Gerrit instance to show a far-right `CI`
column with the number of running jobs on each change's current patchset.

Full spec in `spec/features/033-running-ci-jobs/spec.md`.

---

## Select dashboard changes by tag

Type a single `#tag` in an empty TUI index prompt. Tab cycles through prefix
matches, and Enter highlights the exact matches before the action is applied.

Full spec in `spec/features/032-tag-index-selection/spec.md`.

---

## Look up a live TUI row from the CLI

Run `gcd board '#12'` to show the change assigned to row 12 by the running
dashboard. One TUI owns each tracked-changes file for the current user.

Full spec in `spec/features/030-live-board-row-lookup/spec.md`.

---

## List configured Gerrit instances

Run `gcd board instances` to see the configured names, SSH host and port, and
which instance is the default. Board subcommands are discoverable from `--help`.

Full spec in `spec/features/029-board-instances/spec.md`.

---

## Shared daemon for the dashboard and CLI

One local daemon watches and manages changes across configured Gerrit instances,
owns Gerrit connections and plugins, and serves the same numbered board view to
the TUI and CLI. Non-interactive commands support machine-readable output.

Full spec in `spec/features/031-shared-daemon/spec.md`.

---

## Add tracked changes from the CLI

Run `gcd board add <change> [<change> ...]` to add Gerrit changes to the
TUI board using the same selectors as `gcd board comments`. Every change
must resolve before anything is saved. Existing tracked entries are kept.

Full spec in `spec/features/028-board-add/spec.md`.

---

## Board change comments

Run `gcd board comments <change> [--json]` to read all published comments
visible to you, including inline comments on older patch sets. Select a
Gerrit instance by name, use the configured default, or look up a bare change
number across all instances.

Full spec in `spec/features/027-board-comments/spec.md`.

---

## System-wide install (XDG file locations)

`gcd` must work when installed as a tool (`uv tool install .`), independent of the
repo checkout. Default file locations follow the XDG base directory spec:

- config: `$XDG_CONFIG_HOME/gcd/config.toml` (`--config` default)
- changes: `$XDG_DATA_HOME/gcd/changes.json`
- cache: `$XDG_CACHE_HOME/gcd/cache.json`
- logs: `$XDG_STATE_HOME/gcd/log/`

Default dirs are created on demand. Explicit `changes_file`/`cache_file`/`log_dir`
still resolve relative to the config file and expand `~`. Hand-rolled XDG (no
`platformdirs`), no automatic migration of repo-local files.

---

## Gerrit HTTP connection configuration

Add optional per-instance `http_*` settings for future Gerrit REST API clients:
an explicit base URL, optional basic-auth credentials, request timeout, and TLS
verification. Parse them into a typed immutable value on `GerritInstance` with
strict startup validation and safe defaults.

This feature adds configuration infrastructure only. It makes no HTTP requests,
does not replace SSH operations, and does not change the `ci_errors` plugin.

Full spec in `spec/features/026-gerrit-http-config/spec.md`.

---

## Navigation and selecting using arrows

If the arrow is used when index is expected:
  - symbol `*` appears next to the first index in list of changes
  - arrows `up` and `down` navigates this symbol on the list of chanegs, symbol
  `*` should move.
  - it should rotate, meaning when it's on the first change (on top of a list)
  and arrow `up` is pressed, it should move to the last one. (ofc also in other way)
  - when `<space>` is pressed, the change should be marked as **selected**.
  - selecting a already selected change unselects it
  - selected change should be makred with bolding the index number
  - when pressing `<enter>` all selected changes should be passed for
  operatons, as it would if selected with notation
  - pressing `<esc>` unselects all changes and abort the operaton, as normally would
  - changes should never be selected outside of chosing index input
  - selection writes notation: toggling rewrites the typed input (`2-4` + row 6 → `2-4,6`)
  - `<enter>` with nothing selected acts on the cursor row

Full spec in `spec/features/015-arrows/spec.md`.

---

## Activity dot and footer info line

The header's "refreshed HH:MM:SS" was a misleading freshness signal and gave no
cue that Gerrit work was in flight. Instead of a spinner/countdown, the footer
info line shows a static activity dot:

```
○ | 2 instances · 3 plugins | interval: 30s              (idle)
● | 2 instances · 3 plugins | interval: 30s | ssh: 12    (busy, show_ssh_counter = true)
```

- `●` (bold yellow) while any Gerrit SSH request is in flight — refresh,
  fetch, review operations; `○` (dim) when idle.
- Tracked by an in-flight counter in `SSHCommunication.execute_ssh_request`.
  The main loop repaints only when the busy state flips; blocking review ops
  repaint once on the main thread before the SSH call so the dot is visible
  while the UI is frozen.
- Plugin count = unique plugins enabled across instances.
- SSH request counter is hidden unless `show_ssh_counter = true` (default false).
- Config path removed from the TUI; it is logged on startup and reload instead.
