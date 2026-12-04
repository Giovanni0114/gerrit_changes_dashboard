# Add tracked changes from the CLI

```text
gcd board add <change> [<change> ...]
```

Use the [board change selector](../027-board-comments/spec.md#cli-and-selection).
Verify the exact Gerrit change number on the named instance for `instance:number`
or on the configured default for `:number`. A bare number must match exactly one
instance, and every configured instance must be reachable for that lookup.

After all selectors resolve, append new entries in argument order to the tracked
changes file configured for the TUI. A change is identified by its number and
instance. Repeated selectors and already-tracked changes, including entries marked
deleted, do not add another entry or alter existing tracking state. The TUI
loads new entries using its normal file polling and refresh. The command does
not update the Gerrit cache or modify Gerrit itself.

On success, identify the added or already-tracked changes on stdout and exit zero.
Missing or invalid arguments are usage errors. Unresolved selectors or errors
reading or saving the tracked changes file exit nonzero with a diagnostic on
stderr and no success output. Failures must not save a partial batch. The board
listing flags `--json` and `--reload` do not apply to `add`.
