"""TC-201..205 — user-facing behaviour: key sequences dispatch the right action.

Drives the real ``InputHandler`` against a ``SpyAppContext`` (see conftest): a
protocol-generated spy that records dispatched calls while reusing a real
``AppConfig`` so instance resolution stays meaningful. This isolates the input
layer from ``App`` construction entirely.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import idx

from gcd.core.config import Layout
from gcd.core.models import AppContext, TrackedChange
from gcd.core.utils import Arrow
from gcd.tui.app import App


def _send(handler, *keys):
    for key in keys:
        handler.handle_key(key)


def test_spy_conforms_to_appcontext_protocol(spy_ctx):
    # The spy is a structural stand-in for the real boundary.
    assert isinstance(spy_ctx, AppContext)


def test_add_change_sequence_dispatches_add_change(input_handler, spy_ctx):
    # TC-201
    _send(input_handler, "a", "4", "2", "<enter>", "<enter>")

    spy_ctx.add_change.assert_called_once_with(42, spy_ctx.config.default_instance.name)


def test_toggle_sequence_dispatches_toggle_with_index(input_handler, spy_ctx):
    # TC-202
    _send(input_handler, " ", "w", "1", "<enter>")

    spy_ctx.toggle_waiting.assert_called_once_with(idx(1))


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (("1", "<enter>"), b"67890"),
        (("1", ",", "3", "<enter>"), b"12345 67890"),
        ((Arrow.DOWN, " ", Arrow.DOWN, Arrow.DOWN, " ", "<enter>"), b"12345 67890"),
        ((*"#copy", "<enter>", "<enter>"), b"12345 67890"),
        ((*"1,4-5", "<enter>"), b"67890 67890"),
        (("a",), b"12345 24680 67890 67890"),
    ],
)
def test_copy_change_numbers_writes_plain_text(
    app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keys: tuple[str | Arrow, ...], expected: bytes
) -> None:
    first = TrackedChange(67890, "prod", comments=["#copy"])
    other = TrackedChange(24680, "prod")
    tagged = TrackedChange(12345, "staging", comments=["#copy"])
    same_number = TrackedChange(67890, "staging", disabled=True)
    for change in (first, other, tagged, same_number):
        app.changes.append(change)
    app.changes.set_map([first.id, other.id, tagged.id, first.id, same_number.id])

    clipboard = tmp_path / "clipboard"
    helper = tmp_path / "wl-copy"
    helper.write_text('#!/bin/sh\n/bin/cat > "$TEST_CLIPBOARD"\n')
    helper.chmod(0o700)
    monkeypatch.setenv("WAYLAND_DISPLAY", "test-display")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("TEST_CLIPBOARD", str(clipboard))

    _send(app.input, " ", "s", *keys)

    assert clipboard.exists(), app.status_msg
    assert clipboard.read_bytes() == expected


def test_copy_change_numbers_reports_failure(app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    change = TrackedChange(67890, "prod")
    app.changes.append(change)
    app.changes.set_map([change.id])
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)

    _send(app.input, " ", "s", "1", "<enter>")

    assert "Could not copy to clipboard" in app.status_msg


def test_comment_sequence_dispatches_add_comment(input_handler, spy_ctx):
    # TC-203
    _send(input_handler, " ", "c", "a", "1", "<enter>", "h", "i", "<enter>")

    spy_ctx.add_comment.assert_called_once_with(idx(1), "hi")


def test_publish_message_sequence_dispatches_selected_changes_and_message(input_handler, spy_ctx):
    _send(
        input_handler,
        " ",
        "r",
        "p",
        "1",
        ",",
        "3",
        "<enter>",
        "L",
        "o",
        "o",
        "k",
        "s",
        " ",
        "g",
        "o",
        "o",
        "d",
        "<enter>",
    )

    spy_ctx.review_message.assert_called_once_with(idx(1, 3), "Looks good")


def test_publish_message_tab_does_not_complete_local_comment_tags(input_handler, spy_ctx):
    spy_ctx.changes.append(TrackedChange(1, "prod", comments=["#urgent"]))

    _send(input_handler, " ", "r", "p", "1", "<enter>", "#", "u", "<tab>", "<enter>")

    spy_ctx.review_message.assert_called_once_with(idx(1), "#u")


def test_esc_cancels_while_entering_review_message(input_handler, spy_ctx):
    _send(input_handler, " ", "r", "p", "1", "<enter>", "n", "o", "<esc>")

    spy_ctx.review_message.assert_not_called()
    assert input_handler.sequence == []
    assert input_handler.current_action is None


def test_wildcard_index_produces_wildcard_index(input_handler, spy_ctx):
    # TC-204
    _send(input_handler, " ", "w", "a")

    spy_ctx.toggle_waiting.assert_called_once_with(idx(wildcard=True))


def test_esc_aborts_sequence(input_handler, spy_ctx):
    # TC-205
    _send(input_handler, " ", "w", "<esc>")

    spy_ctx.toggle_waiting.assert_not_called()
    assert input_handler.sequence == []
    assert input_handler.current_action is None


def test_index_tag_completion_cycles_individual_matching_tags(input_handler, spy_ctx) -> None:
    spy_ctx.changes.append(TrackedChange(1, "prod", comments=["#alpine", "#alpha", "#other"]))

    _send(input_handler, " ", "w", "#", "a", "l", "<tab>")
    assert input_handler.input == "#alpha"

    _send(input_handler, "<tab>")
    assert input_handler.input == "#alpine"

    _send(input_handler, "<tab>")
    assert input_handler.input == "#alpha"


def test_tag_selection_previews_exact_matches_and_includes_hidden_changes(app) -> None:
    visible = TrackedChange(1, "prod", comments=["#triage"])
    hidden = TrackedChange(1, "staging", comments=["#hidden", "#triage"])
    similar = TrackedChange(2, "prod", comments=["#triage-later"])
    for change in (visible, hidden, similar):
        app.changes.append(change)
    app.config.layout = Layout.TAGS
    app.config.hide_tags = ["#hidden"]
    app.build()

    _send(app.input, " ", "w", *"#triage", "<enter>")
    tables, row_map = app.make_tables()
    assert row_map == [visible.id, similar.id]
    assert next(iter(tables[0].columns[0].cells)).style == "bold not dim"
    assert next(iter(tables[1].columns[0].cells)).style == "dim"
    assert "1 hidden" in app.input.prompt()
    assert not any(change.waiting for change in (visible, hidden, similar))

    app.config.layout = Layout.DEFAULT
    app.build()
    _send(app.input, "<enter>")

    assert visible.waiting and hidden.waiting
    assert not similar.waiting


@pytest.mark.parametrize("final_key", ["<enter>", "<esc>"])
def test_tag_selection_stays_highlighted_during_comment_prompt(app, final_key: str) -> None:
    first = TrackedChange(1, "prod", comments=["#triage"])
    second = TrackedChange(2, "prod", comments=["#other", "#triage"])
    for change in (first, second):
        app.changes.append(change)
    app.build()

    _send(app.input, " ", "c", "a", *"#triage", "<enter>", *"note")

    tables, _ = app.make_tables()
    assert [cell.style for cell in tables[0].columns[0].cells] == ["bold not dim"] * 2

    _send(app.input, final_key)

    assert all(("note" in change.comments) == (final_key == "<enter>") for change in (first, second))
    tables, _ = app.make_tables()
    assert [cell.style for cell in tables[0].columns[0].cells] == ["dim", "dim"]


@pytest.mark.parametrize("selector", ["#missing", "#triage,1,4", "#"])
def test_invalid_tag_selector_keeps_index_prompt_open(app, selector: str) -> None:
    change = TrackedChange(1, "prod", comments=["#triage"])
    app.changes.append(change)
    app.build()

    _send(app.input, " ", "w", *selector, "<enter>")

    assert app.input.input == selector
    assert not change.waiting


def test_index_tag_mode_cannot_start_after_a_row_number(app) -> None:
    change = TrackedChange(1, "prod", comments=["#triage"])
    app.changes.append(change)
    app.build()

    _send(app.input, " ", "w", "1", "#", "<enter>")

    assert change.waiting


def test_buffered_confirmation_waits_until_tag_preview_can_render(app) -> None:
    change = TrackedChange(1, "prod", comments=["#triage"])
    app.changes.append(change)
    app.build()

    for key in (" ", "w", *"#triage", "<enter>", "<enter>"):
        app.key_queue.put(key)

    app._check_pending_input()

    tables, _ = app.make_tables()
    assert next(iter(tables[0].columns[0].cells)).style == "bold not dim"
    assert not change.waiting

    app._check_pending_input()

    assert change.waiting


def test_open_in_new_window_handles_a_tag_target_removed_during_preview(app) -> None:
    change = TrackedChange(1, "prod", comments=["#triage"], deleted=True)
    app.changes.append(change)
    app.build()

    _send(app.input, " ", "O", *"#triage", "<enter>")
    app.changes.remove_all_deleted()
    app.build()
    _send(app.input, "<enter>")

    assert "No matching changes" in app.status_msg
