# Board change comments

## Goal

Read the complete visible, published discussion on a Gerrit change from the
terminal, with a JSON option for scripts. Establish a selector that future
single-change `board` operations can reuse.

## CLI and selection

```text
gcd board comments <change> [--json]
```

The selector uses a positive decimal Gerrit change number, independent of board
row order or whether the change is tracked. The accepted forms are:

| Selector | Meaning |
| --- | --- |
| `work:12345` | Select change `12345` on the configured instance named `work`. |
| `:12345` | Select change `12345` on the configured default instance. |
| `12345` | Look up `12345` on every configured instance. Proceed only when exactly one matches and all lookups succeed. |

A match is a change Gerrit makes visible to the configured SSH account on that
instance. Bare-number lookup queries all configured instances, regardless of
local board or cache contents. On multiple matches, report the qualified
selectors so the user can choose one. If fewer than two are confirmed and any
lookup fails, report that uniqueness could not be verified and suggest a
qualified selector. With no matches and all queries successful, report that the
change was not found. A qualified selector contacts only the selected instance;
an unknown name or missing default fails before contacting Gerrit.

Plain `board`, `board --json`, and `board --reload` retain their existing listing
behavior. To request JSON for comments, put `--json` after `comments`.
`--reload` only applies to the board listing. There is no author filter.

## Data flow

Keep the selector and instance resolution at the CLI boundary, independent of
comment formatting. Use the existing Gerrit SSH transport. A bare selector first
resolves the target using exact `change:<number>` queries; the selected target is
then queried with `--comments --patch-sets`. For a qualified selector, the
comment query itself can confirm the change exists.

Include Gerrit's change-level messages and published file and line comments from
each visible patch set. Read inline comments from `patchSets` so the current
patch set is included once. Include all authors and preserve repeated text that
belongs to separate entries. Unpublished drafts are outside the result. The
comments command does not write to the board or its cache. Existing consumers of
the change-message query keep their current behavior.

## Output and errors

Default output identifies the change and prints each message with its author and
the available context (timestamp for change messages; patch set, file, and line
for inline comments). Preserve multiline text and display it literally. Show
change messages in the order Gerrit returns them, followed by inline comments in
patch-set order, preserving Gerrit's order within each patch set. Show an
explicit empty state when there are no comments.

JSON output is a single object with `instance`, `number`, and a `comments`
array, in the same order as the text view. Each entry has `kind` (`message` or
`inline`), `message`, and `reviewer` (the available Gerrit account fields, or
`null`); include `timestamp`, `patch_set`, `file`, `line`, and `id` where Gerrit
provides them and they apply. An empty discussion has `comments: []`.

Success exits zero. Invalid syntax exits with the CLI usage error. An unresolved
change, configuration lookup error, SSH error, or Gerrit query error exits
nonzero with a diagnostic on stderr and no result on stdout, including with
`--json`. A successful Gerrit response with absent comment arrays is an empty
discussion; a failed query must not look like a successful empty discussion.

## Verification

Exercise the normal CLI path with representative mocked Gerrit responses. See
[test cases](test-cases.md) for selector, rendering, and compatibility checks.
