# Changelog

## [0.1.1] — Unreleased

### Added

- The TUI shows the current patch set beside the change number (for example, `12345/3`). The new **Age** column shows time since the last Gerrit update. Board JSON exposes the same timestamp as `updated_at`.
- Press `Tab` to switch to `by_age`, or set `default_layout = "by_age"` in `[config]`. The most recently updated changes appear first. Changes without a timestamp appear last.
- Hide optional columns in `config.toml`. Age is visible by default. CI appears when at least one instance has a CI database configured.

  ```toml
  [columns]
  hide_ci = true
  hide_age = true
  ```

  Hiding **CI** stops TUI queries to MongoDB and clears live CI counts. `gcd board --reload` still queries configured CI databases. Hiding **Age** removes `by_age` from the layout cycle and resets a configured `by_age` default to `default`.
- `gcd --init` includes example column settings. `gcd board --config` shows their effective values in text and JSON.

### Changed

- The TUI displays cached changes immediately while Gerrit refreshes in the background.
- The TUI and `gcd board --reload` group Gerrit queries by instance to reduce SSH requests on large boards.
- Batch review actions report failures together and trigger at most one refresh per batch.

### Fixed

- Changes marked `MERGED` by Gerrit now appear as submitted even when the approval list lacks a `SUBM` vote.

## [0.1.0]

### Added

- Use `gcd board` to list tracked changes from the cache and `gcd board INDEX` to inspect a row in the running TUI. Use `--comments` for the current patch set, `--comments-all` for published comments across all patch sets, or `--json` for scripts.
- Track changes from the command line with `gcd add`.
- View passed, running, and failed CI job counts for the current patch set in the TUI and CLI when MongoDB is configured.
- Select changes by `#tag` in index prompts and press `Space` then `s` to copy a Gerrit change number.
- Generate shell completions with `gcd completion bash` or `gcd completion zsh`.

### Fixed

- The CLI and TUI now lock files, merge concurrent edits, and write updates atomically when saving `changes.json` and `cache.json`.

[0.1.1]: https://github.com/Giovanni0114/gerrit_changes_dashboard/compare/v0.1.0...1b446e5e876dec307fe50fe4fd4f4fd0c10ebfab
[0.1.0]: https://github.com/Giovanni0114/gerrit_changes_dashboard/tree/v0.1.0
