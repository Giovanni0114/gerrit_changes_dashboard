# Shared daemon acceptance cases

Use isolated config, state, cache, and runtime paths with fake Gerrit endpoints.

| Scenario | Expected behavior |
| --- | --- |
| Two instances return the same change number | Both appear as distinct board rows. Refresh, tracking, and Gerrit actions target the intended instance only. Unqualified lookup reports ambiguity. |
| Scoped and cross-instance queries | The daemon contacts only the named instance for a scoped query and returns instance-qualified results for an all-instance query. |
| One instance fails during a refresh | Other instances continue working. The response identifies the failed instance and retains its previous data as stale. JSON partial results exit nonzero. |
| No TUI or CLI is connected | The running daemon continues scheduled refreshes. A later client can list the current numbered board. |
| TUI switches layout or refresh changes ordering | Compare the rendered rows with `board --json` and `board '#12' --json`. The CLI returns the confirmed assignment, or a retryable error during the handoff, including between painting and acknowledging the new frame. |
| Grouped layout hides groups or repeats a change | The TUI and CLI agree on each assigned index, including repeated identities and rows below the terminal viewport. Hidden rows do not consume indices. |
| First paint, suspended dashboard, or TUI disconnect | Wait or return a retryable error while an attached TUI has no active display. On disconnect, serve the daemon's headless view and ignore late acknowledgments. |
| Lookup races with a later reorder | Once resolved, a request keeps the original stable identity. A missing index yields an error, not a Gerrit-number lookup. |
| Concurrent board changes and daemon startup | Concurrent successful tracking operations survive restart. A second daemon cannot take ownership of the same state. |
| Config and plugin inspection | Clients see one effective config and per-instance plugin status. Plugins run once per configured instance, and neither text nor JSON exposes credentials. A mismatched client `--config` fails. |
| Missing daemon or command failure in JSON mode | The CLI returns a machine-readable error and nonzero status; it does not open the shared state or fall back to a direct Gerrit request. |
