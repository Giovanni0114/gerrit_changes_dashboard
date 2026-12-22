"""Rendering refreshes only on demand (auto_refresh disabled).

With Rich's Live auto-refresh thread turned off to save idle CPU, the app must
explicitly force a paint (refresh=True) whenever something changed, and must
notice terminal resizes itself since the thread no longer covers them.
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Event
from unittest.mock import MagicMock, call

import pytest
from conftest import FakeGerrit
from rich.console import Console
from rich.live import Live

import gcd.tui.app as app_module
from gcd.cli import board
from gcd.core.config import Layout
from gcd.core.live_board import LiveBoard, LiveBoardError, lookup_row
from gcd.core.models import ApprovalEntry, GerritInstance, TrackedChange


def test_visual_update_forces_refresh_when_needed(app):
    live = MagicMock()
    app.build = MagicMock(return_value="RENDERABLE")
    app.needs_visual_update = True

    app.visual_update_if_needed(live)

    assert live.update.call_args == call("RENDERABLE", refresh=True)
    assert app.needs_visual_update is False


@pytest.fixture
def owner(app, live_runtime):
    with LiveBoard(app.changes.path) as live_board:
        app._live_board = live_board
        yield live_board


def _identity(record: dict) -> tuple[str, int]:
    return record["instance"], record["number"]


def _terminal_live() -> MagicMock:
    live = MagicMock()
    live.console.is_terminal = True
    live.console.is_dumb_terminal = False
    return live


def test_live_snapshot_follows_completed_paint(app, owner):
    change = TrackedChange(42, "staging", comments=["before"])
    app.changes.append(change)
    app.changes.append(TrackedChange(42, "prod"))
    live = _terminal_live()
    app.config.layout = Layout.DEFAULT
    app.needs_visual_update = True
    app.visual_update_if_needed(live)

    def lookup_during_paint(*args, **kwargs):
        old = lookup_row(owner.changes_path, 1)
        assert _identity(old) == ("staging", 42)
        assert old["comments"] == ["before"]

    change.comments.append("after")
    live.update.side_effect = lookup_during_paint
    app.config.layout = Layout.INSTANCES
    app.needs_visual_update = True
    app.visual_update_if_needed(live)
    assert _identity(lookup_row(owner.changes_path, 1)) == ("prod", 42)
    assert lookup_row(owner.changes_path, 2)["comments"] == ["before", "after"]


def test_live_snapshot_uses_same_row_data_as_paint(app, owner, monkeypatch):
    change = TrackedChange(42, "prod", project="old", subject="before refresh")
    app.changes.append(change)
    build_table = app_module.build_table

    def paint_then_refresh(*args, **kwargs):
        table = build_table(*args, **kwargs)
        change.project = "new"
        change.subject = "after refresh"
        return table

    monkeypatch.setattr(app_module, "build_table", paint_then_refresh)
    app.needs_visual_update = True
    app.visual_update_if_needed(_terminal_live())

    record = lookup_row(owner.changes_path, 1)
    assert (record["project"], record["subject"]) == ("old", "before refresh")


def test_live_row_json_preserves_refresh_error(
    app: app_module.App,
    owner: LiveBoard,
    fake_gerrit: FakeGerrit,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app.changes.append(
        TrackedChange(
            42,
            "staging",
            subject="Previous subject",
            current_patchset_number=5,
            approvals=[ApprovalEntry("Code-Review", "2", "Jane Reviewer")],
        )
    )
    diagnostic = "Gerrit query timed out"
    fake_gerrit.query_response = {"error": diagnostic}
    app._bg_refresh()

    monkeypatch.setenv("TERM", "xterm-256color")
    output = StringIO()
    console = Console(file=output, force_terminal=True, width=160)
    with Live(console=console, screen=True, auto_refresh=False, redirect_stdout=False, redirect_stderr=False) as live:
        app.needs_visual_update = True
        app.visual_update_if_needed(live)
        assert diagnostic in output.getvalue()

        monkeypatch.setattr(sys, "argv", ["gcd", "--config", str(app.config.path), "board", "1", "--json"])
        with pytest.raises(SystemExit) as exc:
            app_module.main()
    assert exc.value.code == 0
    out, err = capsys.readouterr()
    assert not err
    (record,) = json.loads(out)
    assert record["indices"] == [1]
    assert _identity(record) == ("staging", 42)
    assert record["subject"] == "Previous subject"
    assert record["current_patchset_number"] == 5
    assert record["approvals"] == [{"label": "Code-Review", "value": "2", "by": "Jane Reviewer"}]
    assert record["error"] == diagnostic


@pytest.mark.parametrize(
    "old_result",
    [
        {
            "subject": "Change on the first server",
            "currentPatchSet": {
                "number": 4,
                "revision": "first-server-revision",
                "approvals": [{"type": "Verified", "value": "+1", "by": {"name": "CI"}}],
            },
        },
        {"error": "First server timed out"},
    ],
    ids=["success", "error"],
)
def test_refresh_drops_late_results_after_ssh_endpoint_reload(
    app: app_module.App,
    owner: LiveBoard,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    old_result: dict,
) -> None:
    ch = TrackedChange(42, "prod", waiting=True, comments=["Keep this note"])
    app.changes.append(ch)
    assert app.changes.save_changes()
    querying = Event()
    release = Event()
    emit = MagicMock(wraps=app.plugin_manager.emit)
    monkeypatch.setattr(app.plugin_manager, "emit", emit)

    def blocked_query(instance: GerritInstance, change_ids: list[str]) -> dict[str, dict]:
        assert (instance.host, list(change_ids)) == ("gerrit.example.com", ["42"])
        querying.set()
        assert release.wait(timeout=3)
        return {"42": old_result}

    monkeypatch.setattr(app.gerrit_comm, "query_changes", blocked_query)
    with ThreadPoolExecutor(max_workers=1) as background:
        finished = background.submit(app._bg_refresh)
        try:
            assert querying.wait(timeout=3)
            path = app.config.path
            path.write_text(path.read_text().replace("gerrit.example.com", "replacement.example.com"))
            assert app.reload_config(force=True)
            assert app.changes.get_all()[0] is ch
        finally:
            release.set()
        finished.result(timeout=3)

    app._paint(_terminal_live())
    record = lookup_row(owner.changes_path, 1)
    assert record["ssh_endpoint"] == ["replacement.example.com", "22"]
    assert (record["subject"], record["current_revision"], record.get("error")) == (None, None, None)
    assert record["waiting"] is True
    assert record["approvals"] == []
    assert record["comments"] == ["Keep this note"]
    assert not app.cache.has(ch)
    emit.assert_not_called()

    # A CLI reload can assign the visible index to the replacement endpoint's row.
    cli_gerrit = FakeGerrit()

    def replacement_query(instance: GerritInstance, change_ids: list[str]) -> dict[str, dict]:
        assert (instance.host, list(change_ids)) == ("replacement.example.com", ["42"])
        return {"42": {"subject": "Replacement change", "currentPatchSet": {"revision": "replacement-revision"}}}

    monkeypatch.setattr(cli_gerrit, "query_changes", replacement_query)
    monkeypatch.setattr(board, "GerritCommunication", lambda: cli_gerrit)
    monkeypatch.setattr(sys, "argv", ["gcd", "--config", str(path), "board", "--reload", "--json"])
    with pytest.raises(SystemExit) as exc:
        app_module.main()
    assert exc.value.code == 0
    (record,) = json.loads(capsys.readouterr().out)
    assert (record["indices"], record["subject"], record["current_revision"]) == (
        [1],
        "Replacement change",
        "replacement-revision",
    )

    # If disk tracking changes again before repaint, only the rendered row remains.
    app.changes.path.write_text("[]")
    with pytest.raises(SystemExit) as exc:
        app_module.main()
    assert exc.value.code == 0
    (record,) = json.loads(capsys.readouterr().out)
    assert (record["indices"], record["subject"], record["current_revision"]) == ([1], None, None)


def test_endpoint_reload_clears_only_gerrit_metadata(app: app_module.App, owner: LiveBoard) -> None:
    ch = TrackedChange(
        42,
        "prod",
        comments=["#keep", "Local note"],
        waiting=True,
        disabled=True,
        deleted=True,
        subject="Old subject",
        project="Old project",
        owner={"name": "Old owner"},
        url="https://gerrit.example.com/42",
        current_revision="old-revision",
        current_patchset_number=5,
        updated_at=1700000000,
        error="Old error",
        submitted=True,
        abandoned=True,
        is_wip=True,
        approvals=[ApprovalEntry("Code-Review", "2", "Reviewer")],
    )
    unchanged = TrackedChange(43, "staging", subject="Unchanged endpoint", current_revision="kept")
    app.changes.append(ch)
    app.changes.append(unchanged)
    assert app.changes.save_changes()
    app.cache.cache(ch)
    app.cache.cache(TrackedChange(44, "prod", subject="Old cached subject"))
    persisted = json.loads(app.changes.path.read_text())
    app.changes.path.write_text(json.dumps([*persisted, {"number": 44, "instance": "prod"}]))
    path = app.config.path
    path.write_text(path.read_text().replace("[instance.prod]", "[instance.prod]\nport = 29418"))
    assert app.reload_config(force=True)

    assert app.changes.get_all()[0] is ch
    app._paint(_terminal_live())
    record = lookup_row(owner.changes_path, 1)
    assert record["ssh_endpoint"] == ["gerrit.example.com", "29418"]
    for field in (
        "subject",
        "project",
        "owner",
        "url",
        "current_revision",
        "current_patchset_number",
        "updated_at",
        "error",
    ):
        assert record.get(field) is None, field
    assert record["approvals"] == []
    assert not any(record[field] for field in ("submitted", "abandoned", "is_wip"))
    assert all(record[field] for field in ("waiting", "disabled", "deleted"))
    assert record["comments"] == ["#keep", "Local note"]
    assert lookup_row(owner.changes_path, 2)["current_revision"] == "kept"
    assert lookup_row(owner.changes_path, 3)["subject"] is None


def test_refresh_accepts_a_result_after_same_endpoint_reload(
    app: app_module.App, monkeypatch: pytest.MonkeyPatch
) -> None:
    ch = TrackedChange(42, "prod", waiting=True)
    app.changes.append(ch)
    assert app.changes.save_changes()

    def query_during_reload(instance: GerritInstance, change_ids: list[str]) -> dict[str, dict]:
        assert (instance.host, list(change_ids)) == ("gerrit.example.com", ["42"])
        path = app.config.path
        path.write_text(path.read_text().replace("tester@example.com", "different@example.com"))
        assert app.reload_config(force=True)
        assert app.config.default_instance.email == "different@example.com"
        return {
            "42": {
                "subject": "Fresh subject",
                "currentPatchSet": {
                    "revision": "fresh-revision",
                    "approvals": [{"type": "Verified", "value": "+1", "by": {"name": "CI"}}],
                },
            }
        }

    monkeypatch.setattr(app.gerrit_comm, "query_changes", query_during_reload)
    app._bg_refresh()

    assert (ch.subject, ch.current_revision, ch.waiting) == ("Fresh subject", "fresh-revision", False)
    assert ch.approvals == [ApprovalEntry("Verified", "+1", "CI")]
    assert app.cache.has(ch)


def test_live_snapshot_requires_a_terminal_display(app, owner):
    app.changes.append(TrackedChange(42, "prod"))
    console = Console(file=StringIO(), force_terminal=False)
    with Live(console=console, screen=True, auto_refresh=False) as live:
        app.needs_visual_update = True
        app.visual_update_if_needed(live)
        with pytest.raises(LiveBoardError, match="not displayed"):
            lookup_row(owner.changes_path, 1)


@pytest.mark.parametrize(
    ("layout", "expected"),
    [
        (Layout.DEFAULT, [("staging", 42), ("prod", 42), ("staging", 43), ("staging", 42)]),
        (Layout.INSTANCES, [("prod", 42), ("staging", 42), ("staging", 43), ("staging", 42)]),
        (Layout.TAGS, [("prod", 42), ("staging", 42), ("staging", 42)]),
        (Layout.PROJECTS, [("staging", 43), ("prod", 42), ("staging", 42), ("staging", 42)]),
    ],
)
def test_live_snapshot_preserves_layout_rows(app, owner, layout, expected):
    staging = TrackedChange(42, "staging", comments=["#b"], project="z")
    app.changes.append(staging)
    app.changes.append(TrackedChange(42, "prod", comments=["#a"], project="a"))
    app.changes.append(TrackedChange(43, "staging", comments=["#hide"]))
    app.changes.append(staging)
    app.config.layout = layout
    app.config.hide_tags = ["#hide"]

    app.needs_visual_update = True
    app.visual_update_if_needed(_terminal_live())

    for row, identity in enumerate(expected, 1):
        assert _identity(lookup_row(owner.changes_path, row)) == identity
        change = app.changes.at(row - 1)
        assert (change.instance, change.number) == identity
    with pytest.raises(LiveBoardError, match="not assigned"):
        lookup_row(owner.changes_path, len(expected) + 1)


def test_live_snapshot_unavailable_during_editor(app, owner, monkeypatch):
    app.changes.append(TrackedChange(42, "prod"))
    app.needs_visual_update = True
    live = _terminal_live()
    app.visual_update_if_needed(live)

    def editor(target):
        with pytest.raises(LiveBoardError, match="not displayed"):
            lookup_row(owner.changes_path, 1)

    monkeypatch.setattr(app, "_run_editor", editor)
    monkeypatch.setattr(app, "reload_config", lambda **kwargs: False)
    app.pending_editor = "changes"
    app._check_pending_editor(live)
    app.visual_update_if_needed(live)
    assert _identity(lookup_row(owner.changes_path, 1)) == ("prod", 42)


def test_live_snapshot_initial_paint_and_shutdown(app, owner, monkeypatch):
    app.changes.append(TrackedChange(42, "prod"))

    def check_hidden(*args):
        with pytest.raises(LiveBoardError, match="not displayed"):
            lookup_row(owner.changes_path, 1)

    def check_visible():
        assert _identity(lookup_row(owner.changes_path, 1)) == ("prod", 42)
        app.running = False

    live = _terminal_live()
    live.__enter__.side_effect = lambda: (check_hidden(), live)[1]
    live.__exit__.side_effect = check_hidden
    monkeypatch.setattr(app_module, "Live", lambda *args, **kwargs: live)
    monkeypatch.setattr(app_module, "Thread", MagicMock())
    monkeypatch.setattr(app, "_check_pending_input", check_visible)
    app.run()


def test_duplicate_tui_fails_before_clear_cache(config, config_path, live_runtime, monkeypatch, capsys):
    cache_contents = config.cache_path.read_bytes()
    monkeypatch.setattr(sys, "argv", ["gcd", "--config", str(config_path), "--clear-cache"])
    monkeypatch.setattr(app_module, "NoEcho", lambda: pytest.fail("entered terminal with a duplicate TUI"))
    with LiveBoard(config.changes_path), pytest.raises(SystemExit) as exc:
        app_module.main()
    assert exc.value.code == 1
    assert "already running" in capsys.readouterr().err
    assert config.cache_path.read_bytes() == cache_contents


def test_visual_update_is_noop_when_nothing_changed(app):
    live = MagicMock()
    app.build = MagicMock(return_value="RENDERABLE")
    app.needs_visual_update = False

    app.visual_update_if_needed(live)

    live.update.assert_not_called()


def test_resize_flags_a_visual_update(app, monkeypatch):
    monkeypatch.setattr(app_module, "_console", MagicMock(size=(100, 30)))
    app._last_console_size = (80, 24)
    app.needs_visual_update = False

    app._check_terminal_resize()

    assert app.needs_visual_update is True
    assert app._last_console_size == (100, 30)


def test_no_resize_leaves_flag_untouched(app, monkeypatch):
    monkeypatch.setattr(app_module, "_console", MagicMock(size=(80, 24)))
    app._last_console_size = (80, 24)
    app.needs_visual_update = False

    app._check_terminal_resize()

    assert app.needs_visual_update is False
