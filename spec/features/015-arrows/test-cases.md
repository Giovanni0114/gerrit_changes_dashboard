# Feature 015 test cases: Arrow navigation and selection

### TC-015-01: First arrow shows cursor on row 1
In idx input, `↓` (or `↑`) sets cursor to 1.

### TC-015-02: Cursor wraps
With 3 visible rows: `↑` from 1 → 3; `↓` from 3 → 1.

### TC-015-03: Range is visible rows only
With 3 changes but a 2-entry index map, `↓ ↓ ↓` from row 1 wraps to 1.

### TC-015-04: Empty list — arrows are a no-op
No visible rows: arrows leave cursor `None`.

### TC-015-05: Arrows ignored outside idx input
Top level, submenus and non-idx fields (`text`, `comment_idx`): cursor stays `None`.

### TC-015-06: Left/right ignored
`←`/`→` in idx input do not create or move the cursor.

### TC-015-07: Space toggles cursor row into notation
`↓ ↓ <space>` → input `2`; `↓ <space>` → `2-3`; `↑ <space>` → `3`.

### TC-015-08: Selection merges with typed notation
Type `2-4`, put cursor on 6, `<space>` → `2-4,6`.

### TC-015-09: Unparseable input is not overwritten
Type `3-`, `↓ <space>` → input stays `3-`, status message set.

### TC-015-10: Space without cursor is a separator
Typing `1`, `,`, ` `, `3` without arrows → input `1, 3` (unchanged behaviour).

### TC-015-11: Enter commits selection
`↓ <space> ↓ ↓ <space> <enter>` dispatches `Index({1,3})`.

### TC-015-12: Enter with empty input commits cursor row
`↓ ↓ <enter>` dispatches `Index({2})`.

### TC-015-13: Esc clears cursor and selection
After selecting, `<esc>` → cursor `None`, input `None`, no dispatch.

### TC-015-14: Cursor cleared after action completes
After a dispatched action, cursor is `None`.

### TC-015-15: format_idx_notation compacts ranges
`{1,2,3,5,7,8}` → `1-3,5,7-8`; empty → `""`; round-trips with `parse_idx_notation`.

### TC-015-16: Rendering
`build_table` with `cursor_row=2` renders `*2` in idx cell; selected rows render
idx bold.
