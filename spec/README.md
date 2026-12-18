# Feature specifications

Start with the [feature index](../FEATURES.md). It gives a short description
of each listed feature and points to its specification where available. Some
older entries still point to files that are no longer in this tree.

## Feature IDs and files

Use `spec/features/NNN-short-name/` for a new feature. `NNN` is an unused
three-digit ID in the current feature index and folders. Use lowercase words
separated by hyphens for the short name.

- `spec.md` describes the scope and expected behavior.
- `test-cases.md` lists scenarios and their expected results.

Add a short entry to `FEATURES.md` and link to `spec.md`. For an example, see
the shell completion [specification](features/034-shell-completion/spec.md)
and [test cases](features/034-shell-completion/test-cases.md).

## EPIC IDs

The [timeline](../timeline.md) lists historical IDs such as `EPIC001`. The old
`EPIC001-review-operations` folder held a parent `spec.md` and child folders
such as `EPIC001-001-review-submenu`. The current tree has no EPIC spec folders
and no current layout rule for new EPICs.
