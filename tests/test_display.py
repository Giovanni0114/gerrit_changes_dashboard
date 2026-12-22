"""Display formatting tests for patch-set suffix and compact change age."""

from __future__ import annotations

import pytest
from rich.console import Console

from gcd.core.models import TrackedChange
from gcd.tui.display import build_table, format_age


@pytest.mark.parametrize(
    ("updated_at", "now", "expected"),
    [
        (None, 1_000_000.0, ""),
        (1_000_010, 1_000_000.0, "0s"),
        (1_000_000, 1_000_000.0, "0s"),
        (999_941, 1_000_000.0, "59s"),
        (999_940, 1_000_000.0, "1m"),
        (996_401, 1_000_000.0, "59m"),
        (996_400, 1_000_000.0, "1h"),
        (913_601, 1_000_000.0, "23h"),
        (913_600, 1_000_000.0, "1d"),
        (1_000_000 - 86400 * 29, 1_000_000.0, "29d"),
        (1_000_000 - 86400 * 30, 1_000_000.0, "1mo"),
        (1_000_000 - 86400 * 364, 1_000_000.0, "12mo"),
        (1_000_000 - 86400 * 365, 1_000_000.0, "1y"),
    ],
)
def test_format_age(updated_at: int | None, now: float, expected: str) -> None:
    assert format_age(updated_at, now=now) == expected


def _render_table(table) -> None:
    console = Console(width=200, record=True, color_system="truecolor")
    console.print(table)


def test_build_table_renders_patchset_suffix_and_keeps_link_style() -> None:
    changes = [
        TrackedChange(
            number=123456,
            instance="prod",
            current_patchset_number=12,
            url="https://gerrit.example.com/c/123456",
        ),
        TrackedChange(number=42, instance="prod"),
    ]
    table = build_table(changes, now=1_000_000.0)
    _render_table(table)

    number_column = table.columns[1]
    assert number_column.header == "Number"
    assert number_column.width == 10
    assert number_column.no_wrap is True

    first_cell, second_cell = number_column._cells
    assert first_cell.plain == "123456/12"
    assert "link https://gerrit.example.com/c/123456" in str(first_cell.style)
    assert len(first_cell.spans) == 1
    assert first_cell.plain[first_cell.spans[0].start : first_cell.spans[0].end] == "/12"
    assert "dim" in str(first_cell.spans[0].style)
    assert "link https://gerrit.example.com/c/123456" in str(first_cell.spans[0].style)

    assert second_cell.plain == "42"


def test_build_table_renders_compact_age_column() -> None:
    now = 1_000_000.0
    changes = [
        TrackedChange(number=1, instance="prod", updated_at=int(now - 3 * 3600)),
        TrackedChange(number=2, instance="prod", updated_at=None),
        TrackedChange(number=3, instance="prod", updated_at=int(now - 2 * 86400), abandoned=True),
    ]
    table = build_table(changes, now=now)
    _render_table(table)

    age_column = table.columns[2]
    assert age_column.header == "Age"
    assert age_column.justify == "right"
    assert age_column.no_wrap is True
    assert age_column.width == 4
    assert [cell.plain for cell in age_column._cells] == ["3h", "", "2d"]
    assert "dim" in str(age_column._cells[0].style)
    assert "strike" in str(age_column._cells[2].style)
