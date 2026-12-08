# Look up a live TUI row: test cases

| Case | Expected result |
| --- | --- |
| Change layout in a running TUI so row 12 moves to another change | `gcd board '#12'` follows the newly painted row; it continues to use the prior row until the new paint completes. |
| Query instance, tag, and project layouts with grouping and hidden tags | Each index resolves in rendered order, including separate indices for a change shown more than once. |
| Two instances have the same Gerrit change number | A lookup resolves the instance actually assigned to the row. |
| JSON lookup with local comments or missing Gerrit metadata | Return one record with the right identity and available fields; no SSH or cache writes. |
| Display a selected row with comments and approvals | Show a detail view containing the requested index, change identity, metadata, multiline comments, and all approvals. |
| Select a row with `-s`, including with `--json` | Copy the Gerrit number rather than the row index and preserve normal stdout. On clipboard failure, keep stdout and return a nonzero exit with a diagnostic. |
| Request during refresh and after a repaint | Return one consistent record from the latest completed paint at lookup time. |
| Launch a second TUI for the same file via another config or a symlink | The second launch fails before touching board or cache data; the original still answers lookups. |
| Launch on another tracked-changes file | Both TUIs work; the CLI reaches the board selected by its config. |
| Query before the first paint, during an external editor session, or after shutdown | Fail with a diagnostic and no stdout; lookups resume after the dashboard returns. |
| Kill the TUI and restart it | Lookups fail while it is gone; a new TUI can take ownership and answer again. |
| Query a missing row, malformed selector, or unresponsive endpoint | Fail promptly with no stdout and no fallback. |
| List a board with assigned, repeated and unassigned rows across instances | The table lists assigned changes by first index, displays all indices per change, and lists unassigned changes last in tracking order. |
| List a board without a live TUI | The table keeps tracking order with `—` for each index. |
| Existing board subcommands and JSON | Preserve existing behavior; `#N --reload` reports a usage error. |
