# Board change comments

```text
gcd board INDEX (--comments | --comments-all) [-s] [--json]
```

Resolve `INDEX` against the last completed TUI paint. Use that row's Gerrit
instance and change number for the whole command, even if the TUI repaints.
Contact only that instance. Before making a request, make sure the SSH host
and port in the selected config match the TUI row. Use the SSH transport with
`--comments --patch-sets`. The command does not change Gerrit, the tracked
changes file, or the cache.

Show a published-comments section after the row details. `--comments` includes
inline comments from the current patch set and change messages that start with
its `Patch Set N:` prefix. Report an error if comments exist but the current
patch set is missing. `--comments-all` includes all visible change messages and
inline comments from all visible patch sets, including messages without a prefix. Preserve
multiline text, authors, timestamps, file names, and line numbers. Keep change
messages in Gerrit order, followed by inline comments in patch-set order.
Read inline comments from `patchSets` so the current patch set appears once.
Show an explicit empty state if there are no published comments.

The JSON row record includes `gerrit_comments`. Each comment includes `kind`
(`message` or `inline`), `message`, and `reviewer` (the account fields or `null`).
Include `timestamp`, `patch_set`, `file`, `line`, and `id` when available and
applicable. Keep saved dashboard notes and tags in `comments`.

If the row lookup fails, report the error on stderr and exit nonzero before
contacting Gerrit. If the comment fetch fails, keep the row details, add
`gerrit_comments_error` in JSON, report the error on stderr, and exit nonzero.
`-s` and either comment flag can run together. Both use the same resolved change.

See [test cases](test-cases.md).
