# Shared daemon for the dashboard and CLI

## Goal and scope

Run one local `gcd` daemon per OS user. It owns a shared board that can fetch,
watch, and manage changes across all configured Gerrit instances. The TUI and
CLI use the same effective configuration, Gerrit access, and numbered board
view. Watching continues while the daemon is running, even with no clients
connected. All non-interactive application commands expose JSON for scripts and
agents.

[Live TUI row lookup](../030-live-board-row-lookup/spec.md) can stand on its own
before the daemon exists. In daemon mode, the daemon replaces the TUI-owned
lookup endpoint and defines the authoritative board view, including when no TUI
is attached.

## Daemon and client responsibilities

- **Daemon:** Load one effective configuration, own board and cache writes,
  schedule refreshes, run plugins, and execute Gerrit reads and mutations. Reuse
  the existing config, tracked changes, and cache data. Start daemon mode after
  stopping any standalone TUI or CLI writer using those files.
- **TUI:** Render daemon-provided rows and send commands for layout, refresh,
  tracking, and Gerrit actions. Keep presentation state such as the cursor and
  prompts local. One attached TUI controls the shared numbered view; multiple
  CLI clients can use it concurrently.
- **CLI:** Send operation requests and render text or JSON from the same
  responses. Connect to the daemon over a user-private Unix socket. If the
  daemon is unavailable, report that explicitly rather than accessing Gerrit or
  opening the state files directly.

The daemon's config path is chosen at startup. Clients do not load independent
Gerrit configurations. If a client explicitly supplies `--config`, require it
to identify the daemon's active config; a mismatch fails rather than silently
using another board. The daemon can run independently of a terminal. Starting
the daemon twice must not create two owners of the board.

## Gerrit instances, credentials, and plugins

Identify a change by `(instance, number)` throughout storage, refreshes, queries,
and operations. For example, `neo:12345` and `artinfo:12345` are distinct.
Preserve explicit-instance, default-instance, and all-instance selection where
the current commands support them. An unqualified number must not resolve
silently when more than one instance matches or a failed lookup prevents
confirming uniqueness.

The daemon executes Gerrit and plugin network requests. Use the existing SSH
transport first; add Gerrit HTTP behind the same operation interface later.
The daemon must be able to use the configured SSH identity or agent, and resolve
any future HTTP credentials itself. Clients neither supply nor receive secrets.

The daemon runs each configured plugin for its configured instance once, even
when several clients are connected. `gcd config instances` shows the effective
instance names, configured endpoints, and default instance. `gcd config plugins`
shows plugin enablement and load status per instance, with diagnostics that
omit secrets.

A failed refresh on one instance must not block the others or erase its last
successful cached data. Expose per-instance failures and identify stale results.
Serialize shared board mutations so concurrent clients cannot lose each other's
updates. Background refreshes are independent of the TUI lifecycle.

## Numbered board snapshots

The daemon computes immutable snapshots containing the layout, ordered groups,
and one-based rows. Preserve the TUI's existing layout semantics, including
hidden groups and separate rows for repeated appearances of a change. The
clients render the assigned indices and do not independently sort, filter, or
renumber these rows. A row outside the visible terminal area still belongs to
the numbered view.

With no TUI attached, the latest daemon snapshot is authoritative. With a TUI
attached, `gcd board` and `gcd board '#12'` use the same snapshot the TUI has
confirmed it painted. An updated candidate from a refresh or layout switch does
not replace the confirmed snapshot until the TUI presents it:

1. The TUI obtains the candidate and tells the daemon it is about to change the
   displayed view. The daemon marks the handoff pending before the TUI paints.
2. While pending, requests that depend on the numbered view wait for a bounded
   time or receive a retryable unavailable error. The same applies before the
   first paint and while an attached TUI has suspended its dashboard.
3. After painting, the TUI confirms the snapshot ID. The daemon makes that
   snapshot authoritative. A lost connection ends the attachment and restores
   headless behavior; a late confirmation from the old session has no effect.

Resolve `#N` against one authoritative snapshot at the start of the request.
An unassigned row is an error. Once resolved, use the stable change identity
for any remaining work, even if the board reorders. A row number is not stable
across separate requests. A client acting on an earlier listing should use the
returned `instance:number`; any future mutation that accepts a row selector
must also require the expected snapshot ID and reject a mismatch.

## CLI output and errors

```sh
gcd config instances --json
gcd config plugins --json
gcd query --instance neo --open --json
gcd query --all-instances --open --json
gcd board --json
gcd board '#12' --json
```

Every non-interactive command supports `--json`, including mutations. Emit one
machine-readable result or error to stdout in JSON mode, keeping logs and human
diagnostics out of that stream. Operational errors have stable codes. Partial
success includes both successful results and failures with their instance names;
exit zero only on full success.

The daemon-backed JSON board result is an object with a snapshot ID, layout,
and a `rows` array. Each row includes the index, instance, Gerrit number, and
available board details. An empty board still carries snapshot metadata.
`board '#N'` uses the same shape with one row. This is a deliberate change from
the standalone board's JSON array and must be called out when daemon-backed
commands replace it. Quote `#N` in shells that treat `#` as a comment.

## Verification

See [acceptance cases](test-cases.md). Exercise the normal CLI and TUI entry
points with a local daemon, isolated state, and fake Gerrit transports.
