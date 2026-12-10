# Look up a live TUI row from the CLI

## Goal and CLI

```text
gcd board 12 [-s] [--comments] [--json]
gcd --config custom.toml board 12 [-s] [--comments] [--json]
```

`INDEX` selects the positive, one-based row number assigned by the running TUI
in its latest completed dashboard paint. The lookup works for each layout, including grouped layouts with
hidden rows or the same change assigned to more than one row. A numbered row
still counts if it is outside the visible terminal area.

Show the selected change as a detail view with its TUI index, change identity,
metadata, tracked comments, current patch-set approvals, and running CI job
count and job names from the snapshot. `--json` emits a one-element array with
`indices: [INDEX]`. Missing Gerrit metadata does not invalidate an assigned row.
`--reload` is a usage error with an index. The lookup only contacts Gerrit if
the caller adds [`--comments`](../027-board-comments/spec.md).

`-s` copies just the decimal Gerrit change number to the clipboard, alongside
normal detail or JSON output. If the clipboard is unavailable or the copy
fails, preserve details, report the error on stderr, and exit nonzero. JSON
includes `clipboard_copied` and, on failure, `clipboard_error`.

Board tables show `Index` and `Instance` columns. Both formats list tracked
changes in ascending live TUI index order, then unassigned changes in tracking
order. A change assigned multiple indices appears once, sorted by its first
index and displaying all its indices. Keep rows from the last paint even if
the tracking file has changed. Unassigned changes show `—` or `indices: []` in
JSON. If the TUI snapshot is unavailable, all changes are unassigned.

## Ownership and data flow

- Allow one running TUI per canonical tracked-changes file, per user on the
  same host. The TUI uses the file it opened at startup. Changing `changes_file`
  requires a TUI restart to look up rows through the new path. Configurations
  pointing to the same file reach the same TUI; different boards can run in
  parallel.
- The TUI claims a process-lifetime lock before touching the board or clearing
  the cache. A second launch targeting that board exits nonzero with a clear
  diagnostic. The OS releases the lock when the owning process exits. A new
  owner can replace a stale socket left by a crashed process.
- The TUI owns a read-only Unix-domain socket in a private per-user local
  runtime directory. For `INDEX` the CLI receives one board record or an error;
  for the full table it reads the assignments from a single snapshot. The CLI
  does not derive TUI indices from the tracking file or cached data.
- Capture the ordered row records from the same rows used to build the paint.
  Publish them together, after the paint, as a snapshot the socket handler can
  read safely even while the TUI is busy. A concurrent lookup gets a complete
  snapshot from one paint. The row identity is always the combination of
  Gerrit instance and change number.
- Lookups are unavailable until the first paint, while the TUI temporarily
  leaves its dashboard for an external editor, and once shutdown begins.
  Hold ownership for the full TUI session, including those periods.

## Errors and verification

Invalid row syntax exits with a usage error. No running TUI, a dashboard that
is not currently displayed, an unassigned row, or unusable local communication
exits nonzero with a diagnostic on stderr and no result on stdout, including
with `--json`. Use a bounded wait for an unresponsive TUI. Never fall back to
the tracked file's ordering.

Exercise the CLI and TUI together for layout changes and lifecycle behavior.
Use isolated paths and avoid real Gerrit calls. See [test cases](test-cases.md).
