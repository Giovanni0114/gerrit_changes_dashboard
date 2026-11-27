# Feature 015: Arrow navigation and selection

## Status

Design approved; implementation in progress.

## Background

Every change-targeting action (`<Space>w`, `<Space>x`, `<Space>r…`, `<Space>c…`,
`<Space>o`, …) asks for an `idx` field typed in index notation (`3`, `1-2,5`,
`a`). The key reader already decodes arrows (`gcd/core/utils.py::Arrow`) and
`InputHandler.handle_key` had a `# TODO: arrow navigation` no-op.

The earlier version of this spec (removed in pm `892853d`) used a separate
"cursor mode" with its own selection set that was discarded when a digit was
typed. This version replaces it: the arrow selection **is** the notation text.

## Behaviour

Active only while the current input field is `idx`. Arrows anywhere else, and
`←`/`→` everywhere, are ignored. Nothing is ever selected outside idx input.

### Cursor

- First `↑` or `↓` shows the cursor on row 1: the idx cell renders as `*1`.
- Further `↑`/`↓` move the cursor and wrap (top + `↑` → last, last + `↓` → top).
- The range is the **visible** rows (`Changes` index map), so rows hidden by
  the TAGS layout (`hide_tags`) are not reachable. Empty list → arrows no-op.
- If the visible list shrinks below the cursor (refresh, reload) the cursor is
  clamped to the last row on the next move.
- Typing notation characters does not move or clear the cursor.

### Selecting — selection writes notation

- `<space>` with an active cursor: parse the current input, toggle the cursor
  row in that set, and rewrite the input as compact notation (`1-3,5`).
  - Typed `2-4`, cursor on 6, `<space>` → `2-4,6`.
  - Toggling a selected row removes it (`2-4,6`, cursor on 3 → `2,4,6`).
  - Unparseable input (e.g. `3-`): toggle is skipped, status shows an error.
- `<space>` without a cursor keeps its old meaning (ignored separator).
- Selected rows render the idx **bold** (on top of the existing underline of
  rows in the live `current_index`).

### Confirm / cancel

- `<enter>` commits the input as before.
- `<enter>` with an empty input and an active cursor commits the cursor row.
- `<esc>` clears cursor, selection and aborts the action (existing `reset()`).

### Prompt

While the cursor is active, the idx prompt appends `[↑↓ move, space select]`.

## Code changes

- `gcd/tui/input_handler/utils.py`: `format_idx_notation(values) -> str`,
  inverse of `parse_idx_notation` producing compact ranges.
- `gcd/core/changes.py`: `Changes.visible_count()` → `len(_index_map)`.
- `gcd/tui/input_handler/input_engine.py`: `InputHandler.cursor: int | None`,
  arrow + space + enter handling, cleared in `reset()`.
- `gcd/tui/display.py`: `build_table(..., cursor_row=None)`; idx column width 3,
  `*N` on cursor row, bold idx for selected rows.
- `gcd/tui/app.py`: pass `self.input.cursor` to every `build_table` call.

## Non-goals

- Mouse support, PageUp/PageDown, Home/End.
- Selection outside the `idx` field (e.g. `comment_idx`).
- Scrolling the table to follow the cursor.
