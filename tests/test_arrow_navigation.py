"""TC-015 — arrow navigation and selection while entering an ``idx`` field."""

from __future__ import annotations

import pytest
from helpers import idx
from rich.console import Console

from gcd.core.models import TrackedChange
from gcd.core.utils import Arrow
from gcd.tui.display import build_table
from gcd.tui.input_handler.utils import format_idx_notation, parse_idx_notation

UP, DOWN, LEFT, RIGHT = Arrow.UP, Arrow.DOWN, Arrow.LEFT, Arrow.RIGHT


def _send(handler, *keys):
    for key in keys:
        handler.handle_key(key)


def _populate(spy_ctx, count: int, visible: int | None = None) -> None:
    for number in range(1, count + 1):
        spy_ctx.changes.append(TrackedChange(number, "prod"))
    ids = [ch.id for ch in spy_ctx.changes.get_all()]
    spy_ctx.changes.set_map(ids[: visible if visible is not None else count])


@pytest.fixture
def three(spy_ctx):
    _populate(spy_ctx, 3)
    return spy_ctx


@pytest.fixture
def eight(spy_ctx):
    _populate(spy_ctx, 8)
    return spy_ctx


def _start_toggle_waiting(handler):
    _send(handler, " ", "w")


def test_first_arrow_shows_cursor_on_first_row(input_handler, three):
    # TC-015-01
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN)

    assert input_handler.cursor == 1


def test_first_up_also_starts_on_first_row(input_handler, three):
    # TC-015-01
    _start_toggle_waiting(input_handler)
    _send(input_handler, UP)

    assert input_handler.cursor == 1


def test_cursor_wraps_up_from_top(input_handler, three):
    # TC-015-02
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN, UP)

    assert input_handler.cursor == 3


def test_cursor_wraps_down_from_bottom(input_handler, three):
    # TC-015-02
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN, DOWN, DOWN, DOWN)

    assert input_handler.cursor == 1


def test_cursor_range_is_visible_rows_only(input_handler, spy_ctx):
    # TC-015-03
    _populate(spy_ctx, 3, visible=2)
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN, DOWN, DOWN)

    assert input_handler.cursor == 1


def test_cursor_clamped_when_list_shrinks(input_handler, spy_ctx):
    # TC-015 cursor clamp
    _populate(spy_ctx, 3)
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN, UP)
    spy_ctx.changes.set_map(spy_ctx.changes._index_map[:2])
    _send(input_handler, DOWN)

    assert input_handler.cursor == 1


def test_arrows_noop_on_empty_list(input_handler, spy_ctx):
    # TC-015-04
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN)

    assert input_handler.cursor is None


@pytest.mark.parametrize(
    "prefix",
    [
        [],
        [" "],
        [" ", "c"],
        [" ", "c", "a", "1", "<enter>"],  # text field
        [" ", "c", "d", "1", "<enter>"],  # comment_idx field
    ],
)
def test_arrows_ignored_outside_idx_input(input_handler, three, prefix):
    # TC-015-05
    _send(input_handler, *prefix, DOWN)

    assert input_handler.cursor is None


def test_left_right_ignored(input_handler, three):
    # TC-015-06
    _start_toggle_waiting(input_handler)
    _send(input_handler, LEFT, RIGHT)
    assert input_handler.cursor is None

    _send(input_handler, DOWN, RIGHT)
    assert input_handler.cursor == 1


def test_space_toggles_cursor_row_into_notation(input_handler, three):
    # TC-015-07
    _start_toggle_waiting(input_handler)

    _send(input_handler, DOWN, DOWN, " ")
    assert input_handler.input == "2"

    _send(input_handler, DOWN, " ")
    assert input_handler.input == "2-3"

    _send(input_handler, UP, " ")
    assert input_handler.input == "3"


def test_selection_updates_highlighted_rows(input_handler, three):
    # TC-015-07
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN, " ")

    assert input_handler.selected_rows() == frozenset({1})


def test_selection_merges_with_typed_notation(input_handler, eight):
    # TC-015-08
    _start_toggle_waiting(input_handler)
    _send(input_handler, "2", "-", "4", DOWN, UP, UP, UP, " ")

    assert input_handler.cursor == 6
    assert input_handler.input == "2-4,6"


def test_unparseable_input_is_not_overwritten(input_handler, three):
    # TC-015-09
    _start_toggle_waiting(input_handler)
    _send(input_handler, "3", "-", DOWN, " ")

    assert input_handler.input == "3-"
    assert input_handler.app_context.status_msg


def test_space_without_cursor_is_separator(input_handler, three):
    # TC-015-10
    _start_toggle_waiting(input_handler)
    _send(input_handler, "1", ",", " ", "3")

    assert input_handler.input == "1, 3"


def test_enter_commits_selection(input_handler, three):
    # TC-015-11
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN, " ", DOWN, DOWN, " ", "<enter>")

    three.toggle_waiting.assert_called_once_with(idx(1, 3))


def test_enter_with_empty_input_commits_cursor_row(input_handler, three):
    # TC-015-12
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN, DOWN, "<enter>")

    three.toggle_waiting.assert_called_once_with(idx(2))


def test_esc_clears_cursor_and_selection(input_handler, three):
    # TC-015-13
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN, " ", "<esc>")

    three.toggle_waiting.assert_not_called()
    assert input_handler.cursor is None
    assert input_handler.input is None


def test_cursor_cleared_after_action(input_handler, three):
    # TC-015-14
    _start_toggle_waiting(input_handler)
    _send(input_handler, DOWN, "<enter>")

    assert input_handler.cursor is None


def test_cursor_cleared_when_idx_field_completes(input_handler, three):
    # TC-015-14
    _send(input_handler, " ", "c", "a", DOWN, "<enter>")

    assert input_handler.current_field.name == "text"
    assert input_handler.cursor is None


def test_enter_on_cursor_keeps_row_highlighted_for_next_field(input_handler, three):
    # TC-015-12
    _send(input_handler, " ", "c", "a", DOWN, DOWN, "<enter>")

    assert input_handler.current_field.name == "text"
    assert input_handler.selected_rows() == frozenset({2})


def test_prompt_shows_arrow_hint_when_cursor_active(input_handler, three):
    _start_toggle_waiting(input_handler)
    assert "↑↓" not in input_handler.prompt()

    _send(input_handler, DOWN)
    assert "↑↓" in input_handler.prompt()


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (set(), ""),
        ({4}, "4"),
        ({1, 2, 3, 5, 7, 8}, "1-3,5,7-8"),
        ({10, 2, 3}, "2-3,10"),
    ],
)
def test_format_idx_notation_compacts_ranges(values, expected):
    # TC-015-15
    assert format_idx_notation(values) == expected
    if values:
        assert parse_idx_notation(expected).values == frozenset(values)


def _render_idx_cells(table) -> list:
    console = Console(width=200, record=True, color_system="truecolor")
    console.print(table)
    return table.columns[0]._cells


def test_build_table_marks_cursor_row():
    # TC-015-16
    changes = [TrackedChange(n, "prod") for n in (1, 2, 3)]
    table = build_table(changes, cursor_row=2)
    cells = _render_idx_cells(table)

    assert [c.plain for c in cells] == ["1", "*2", "3"]


def test_build_table_bolds_selected_idx():
    # TC-015-16
    changes = [TrackedChange(n, "prod") for n in (1, 2, 3)]
    table = build_table(changes, frozenset({3}))
    cells = _render_idx_cells(table)

    assert "bold" in str(cells[2].style)
    assert "bold" not in str(cells[0].style)
