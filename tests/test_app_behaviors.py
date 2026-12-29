"""TC-101..116 — core behaviour driven through App / AppContext.

SSH is the ``fake_gerrit`` spy; assertions are on tracked state, live rows,
and which gerrit_comm methods were invoked.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock
from weakref import ref

import pytest
from helpers import add, idx

from gcd.core import changes as changes_module
from gcd.core.config import AppConfig, Layout
from gcd.core.live_board import LiveBoard, lookup_rows
from gcd.core.models import ApprovalEntry, ChangeIdentifier, GerritInstance, TrackedChange
from gcd.plugins.neo_comment_errors import CommentCatcher
from gcd.tui.app import App, _store_result

COMMENT_CATCHER_CONFIG = {
    "start_gate_message": "gate started",
    "start_check_message": "check started",
    "finish_messages": ["finished"],
    "buildset_link_prefix": "buildset",
    "job_line_prefix": "job",
    "success_labels": ["SUCCESS"],
    "failure_labels": ["FAILURE"],
}


def install_comment_catcher(app, *, initialize: bool) -> CommentCatcher:
    plugin = CommentCatcher(app, "prod", COMMENT_CATCHER_CONFIG)
    app.plugin_manager.plugins_per_instance["prod"] = [plugin]
    if initialize:
        plugin.on_init()
    return plugin


# --- adding changes ---


def test_add_change_appends_to_store(app):
    # TC-101
    before = app.changes.count()
    app.add_change(456, "prod")

    assert app.changes.count() == before + 1
    assert app.changes.by_id(ChangeIdentifier(456, "prod")) is not None
    assert app.status_msg  # a status message was set


def test_add_change_emits_tracked_change(app):
    app.plugin_manager.emit = MagicMock()

    app.add_change(456, "prod")

    change = app.changes.by_id(ChangeIdentifier(456, "prod"))
    assert change is not None
    event, instance, emitted_change = app.plugin_manager.emit.call_args.args
    assert (event, instance) == ("new_change", "prod")
    assert emitted_change is change


def test_fetch_open_changes_emits_tracked_change(app):
    app.plugin_manager.emit = MagicMock()
    app.gerrit_comm.open_changes = [{"number": 789, "currentPatchSet": {}}]
    instance = app.config.get_instance_by_name("prod")
    assert instance is not None

    assert app._fetch_open_changes_from_instance(instance) == 1

    change = app.changes.by_id(ChangeIdentifier(789, "prod"))
    assert change is not None
    event, instance, emitted_change = app.plugin_manager.emit.call_args.args
    assert (event, instance) == ("new_change", "prod")
    assert emitted_change is change


@pytest.mark.parametrize("already_tracked", [False, True], ids=["new", "already-tracked"])
def test_fetch_open_changes_deduplicates_by_instance(
    app: App, monkeypatch: pytest.MonkeyPatch, already_tracked: bool
) -> None:
    if already_tracked:
        add(app, 789, instance="prod")
        app.changes.save_changes()
        app.changes.load_changes()
    monkeypatch.setattr(app, "_start_refresh", lambda: None)
    app.gerrit_comm.open_changes = [
        {"number": 789, "currentPatchSet": {}},
        {"number": 789, "currentPatchSet": {}},
        {"number": 790, "wip": True, "currentPatchSet": {}},
    ]

    app.input.handle_key("f")

    assert [change.id for change in app.changes.get_all()] == [
        ChangeIdentifier(789, "prod"),
        ChangeIdentifier(789, "staging"),
    ]


def test_projects_layout_handles_changes_without_project(app):
    app.config.layout = Layout.PROJECTS
    unknown_project = add(app, 789)
    known_project = add(app, 456, project="dashboard")

    tables, index_map = app.make_tables()

    assert len(tables) == 2
    assert index_map == [unknown_project.id, known_project.id]


def test_fetch_open_changes_handles_approvals_after_change_is_available(app):
    install_comment_catcher(app, initialize=True)
    app.gerrit_comm.comments_response = [{"message": "gate started https://ci.example/1"}]
    app.gerrit_comm.open_changes = [
        {
            "number": 789,
            "currentPatchSet": {
                "revision": "abc123",
                "number": 1,
                "approvals": [{"type": "Verified", "value": "+1", "by": {"name": "CI"}}],
            },
        }
    ]
    instance = app.config.get_instance_by_name("prod")
    assert instance is not None

    assert app._fetch_open_changes_from_instance(instance) == 1

    change = app.changes.by_id(ChangeIdentifier(789, "prod"))
    assert change is not None
    assert change.comments == ["Gate started at https://ci.example/1"]


def test_run_initializes_plugins_before_querying_changes(app, monkeypatch):
    install_comment_catcher(app, initialize=False)
    change = add(app, 123)
    app.gerrit_comm.query_response = {
        "number": 123,
        "currentPatchSet": {
            "revision": "abc123",
            "number": 1,
            "approvals": [{"type": "Verified", "value": "+1", "by": {"name": "CI"}}],
        },
    }
    app.gerrit_comm.comments_response = [{"message": "gate started https://ci.example/1"}]
    app.running = False

    class SyncThread:
        def __init__(self, *, target, kwargs=None, daemon=None):
            self.target = target
            self.kwargs = kwargs or {}

        def start(self):
            if self.target == app._bg_refresh:
                self.target(**self.kwargs)

    monkeypatch.setattr("gcd.tui.app.Thread", SyncThread)
    monkeypatch.setattr("gcd.tui.app.Live", MagicMock())

    app.run()

    assert change.comments == ["Gate started at https://ci.example/1"]


def test_run_enters_live_immediately_and_starts_background_refresh_with_disabled(app, monkeypatch):
    add(app, 1)
    add(app, 2, disabled=True)
    app.running = False
    events: list[str] = []

    def fail_sync_query():
        raise AssertionError("run() must not block on synchronous query_active_changes()")

    def record_start_refresh(*, refresh_gerrit: bool = True, include_disabled: bool = False) -> None:
        events.append(f"start_refresh:{refresh_gerrit}:{include_disabled}")

    class RecordingLive:
        def __init__(self, *args, **kwargs):
            events.append("live_init")

        def __enter__(self):
            events.append("live_enter")
            return MagicMock()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(app, "query_active_changes", fail_sync_query)
    monkeypatch.setattr(app, "query_disabled_once", fail_sync_query)
    monkeypatch.setattr(app, "_start_refresh", record_start_refresh)
    monkeypatch.setattr("gcd.tui.app.Thread", MagicMock())
    monkeypatch.setattr("gcd.tui.app.Live", RecordingLive)

    app.run()

    assert events == ["start_refresh:True:True", "live_init", "live_enter"]


def test_do_query_batches_per_instance_and_records_unknown_instances(app):
    prod_one = add(app, 1, instance="prod")
    staging_one = add(app, 2, instance="staging")
    prod_two = add(app, 3, instance="prod")
    unknown = add(app, 4, instance="retired")
    app.gerrit_comm.query_response = {"subject": "Batched"}

    app._do_query([prod_one, staging_one, prod_two, unknown])

    batch_calls = [args for name, args in app.gerrit_comm.calls if name == "query_changes"]
    assert len(batch_calls) == 2
    by_instance = {instance.name: ids for instance, ids in batch_calls}
    assert by_instance == {"prod": ["1", "3"], "staging": ["2"]}
    assert prod_one.subject == "Batched"
    assert prod_two.subject == "Batched"
    assert staging_one.subject == "Batched"
    assert unknown.error == 'unknown instance "retired"'


@pytest.mark.parametrize("number", [None, "789", True, 0, -1])
def test_fetch_open_changes_ignores_invalid_change_numbers(app, number):
    app.plugin_manager.emit = MagicMock()
    app.gerrit_comm.open_changes = [{"number": number, "currentPatchSet": {}}]
    instance = app.config.get_instance_by_name("prod")
    assert instance is not None

    assert app._fetch_open_changes_from_instance(instance) == 0
    assert app.changes.count() == 0
    app.plugin_manager.emit.assert_not_called()


# --- toggles ---


def test_toggle_waiting_flips_flag(app):
    # TC-102
    ch = add(app, 1)
    app.toggle_waiting(idx(1))
    assert ch.waiting is True
    app.toggle_waiting(idx(1))
    assert ch.waiting is False


def test_toggle_deleted_and_disabled_flip_flags(app):
    # TC-103
    ch = add(app, 1)
    app.toggle_deleted(idx(1))
    assert ch.deleted is True

    app.toggle_disabled(idx(1))
    assert ch.disabled is True


# --- comments ---


def test_add_comment_appends(app):
    # TC-104
    ch = add(app, 1)
    app.add_comment(idx(1), "hello")
    assert ch.comments == ["hello"]


def test_edit_last_comment_replaces_last(app):
    # TC-105
    ch = add(app, 1, comments=["first", "second"])
    app.edit_last_comment(idx(1), "new")
    assert ch.comments == ["first", "new"]


def test_delete_comment_removes_addressed(app):
    # TC-106
    ch = add(app, 1, comments=["a", "b", "c"])
    app.delete_comment(idx(1), idx(2))
    assert ch.comments == ["a", "c"]


def test_delete_comment_all_tags_removes_tags(app):
    ch = add(app, 1, comments=["note", "#tag", "follow-up", "#urgent"])

    app.delete_comment_all_tags(idx(1))

    assert ch.comments == ["note", "follow-up"]


def test_fetch_comments_returns_error_for_missing_instance(app):
    ch = add(app, 1, instance="missing")

    result = app.fetch_comments_from_change(ch)

    assert result == {"error": "Instance not found"}
    assert "cannot find instance 'missing'" in app.status_msg


# --- delete / restore lifecycle ---


def test_purge_status_does_not_claim_the_change_is_already_saved(app: App) -> None:
    add(app, 42, deleted=True)
    assert app.changes.save_changes()

    app.purge_deleted()

    assert "Purge requested for 1 change(s)" in app.status_msg
    assert json.loads(app.changes.path.read_text()) == [{"number": 42, "instance": "prod", "deleted": True}]


def test_delete_all_submitted_marks_only_submitted(app):
    # TC-107
    submitted = add(app, 1, submitted=True)
    running = add(app, 2)

    app.delete_all_submitted()

    assert submitted.deleted is True
    assert running.deleted is False


def test_restore_all_clears_deleted(app):
    # TC-108
    a = add(app, 1, deleted=True)
    b = add(app, 2, deleted=True)

    app.restore_all()

    assert a.deleted is False
    assert b.deleted is False


# --- review guards & success ---


def test_review_automerge_guard_no_revision(app):
    # TC-109
    add(app, 1)  # no current_revision
    app.review_set_automerge(idx(1))

    assert not app.gerrit_comm.called("review_set_automerge")
    assert app.status_msg  # feedback given to the user


def test_review_automerge_guard_already_submitted(app):
    # TC-110
    add(app, 1, current_revision="abc", submitted=True)
    app.review_set_automerge(idx(1))

    assert not app.gerrit_comm.called("review_set_automerge")
    assert "already submitted" in app.status_msg


def test_review_automerge_guard_label_present(app):
    # TC-111
    add(app, 1, current_revision="abc", approvals=[ApprovalEntry("Automerge", "1", "bot")])
    app.review_set_automerge(idx(1))

    assert not app.gerrit_comm.called("review_set_automerge")
    assert "already exists" in app.status_msg


def test_review_automerge_success_calls_gerrit(app):
    # TC-112
    app._start_refresh = MagicMock()
    add(app, 1, current_revision="abc")

    app.review_set_automerge(idx(1))

    assert ("review_set_automerge", (app.config.default_instance, "abc")) in app.gerrit_comm.calls
    app._start_refresh.assert_called_once()


def test_review_failure_surfaces_error_and_no_refresh(app):
    # TC-113
    app._start_refresh = MagicMock()
    app.gerrit_comm.review_response = {"error": "boom"}
    add(app, 1, current_revision="abc")

    app.review_set_automerge(idx(1))

    assert "failed" in app.status_msg
    app._start_refresh.assert_not_called()


def test_review_message_publishes_without_starting_refresh(app):
    app._start_refresh = MagicMock()
    add(app, 101, current_revision="deadbeef")

    app.review_message(idx(1), "Looks good")

    assert ("review_message", (app.config.default_instance, "deadbeef", "Looks good")) in app.gerrit_comm.calls
    assert "1 change" in app.status_msg
    assert "green" in app.status_msg
    app._start_refresh.assert_not_called()


def test_review_message_publishes_to_multiple_instances(app):
    add(app, 101, current_revision="prod-revision")
    add(app, 202, instance="staging", current_revision="staging-revision")

    app.review_message(idx(1, 2), "Looks good")

    assert app.gerrit_comm.calls == [
        ("review_message", (app.config.default_instance, "prod-revision", "Looks good")),
        ("review_message", (app.config.instances[1], "staging-revision", "Looks good")),
    ]
    assert "2 changes" in app.status_msg
    assert "green" in app.status_msg


@pytest.mark.parametrize("message", ["", "   "])
def test_review_message_rejects_empty_or_whitespace_only_text(app, message):
    add(app, 101, current_revision="deadbeef")

    app.review_message(idx(1), message)

    assert not app.gerrit_comm.called("review_message")
    assert "empty" in app.status_msg.lower()
    assert "red" in app.status_msg


def test_review_message_reports_missing_revision_without_blocking_valid_change(app):
    add(app, 101)
    add(app, 202, current_revision="cafebabe")

    app.review_message(idx(1, 2), "Please take another look")

    assert app.gerrit_comm.calls == [
        ("review_message", (app.config.default_instance, "cafebabe", "Please take another look"))
    ]
    assert "1 of 2" in app.status_msg
    assert "#101" in app.status_msg
    assert "yellow" in app.status_msg


def test_review_message_reports_gerrit_failure_without_blocking_later_change(app):
    add(app, 101, current_revision="bad")
    add(app, 202, current_revision="good")
    responses = iter([{"error": "permission denied"}, {"success": True}])

    def review_message(instance, revision, message):
        app.gerrit_comm._record("review_message", instance, revision, message)
        return next(responses)

    app.gerrit_comm.review_message = review_message

    app.review_message(idx(1, 2), "Please take another look")

    assert [args[1] for name, args in app.gerrit_comm.calls if name == "review_message"] == ["bad", "good"]
    assert "1 of 2" in app.status_msg
    assert "#101" in app.status_msg
    assert "permission denied" in app.status_msg
    assert "yellow" in app.status_msg


def test_review_message_reports_unknown_instance_without_blocking_valid_change(app):
    add(app, 101, instance="retired", current_revision="unknown")
    add(app, 202, current_revision="good")

    app.review_message(idx(1, 2), "Please take another look")

    assert app.gerrit_comm.calls == [
        ("review_message", (app.config.default_instance, "good", "Please take another look"))
    ]
    assert "1 of 2" in app.status_msg
    assert "#101" in app.status_msg
    assert "retired" in app.status_msg
    assert "yellow" in app.status_msg


def test_review_message_preserves_no_matching_changes_error(app):
    app.review_message(idx(9), "Looks good")

    assert not app.gerrit_comm.called("review_message")
    assert "No matching changes" in app.status_msg
    assert "red" in app.status_msg


def test_review_message_reports_every_failure_when_nothing_is_published(app):
    add(app, 101)
    add(app, 202, instance="retired", current_revision="unknown")

    app.review_message(idx(1, 2), "Looks good")

    assert not app.gerrit_comm.called("review_message")
    assert "0 of 2" in app.status_msg
    assert "#101" in app.status_msg
    assert "#202" in app.status_msg
    assert "red" in app.status_msg


@pytest.mark.parametrize(
    ("method_name", "extra_args", "gerrit_method", "gerrit_args"),
    [
        ("review_set_automerge", (), "review_set_automerge", ()),
        ("review_code_review", (2,), "review_code_review", (2,)),
        ("review_abandon", (), "review_abandon", ()),
        ("review_restore", (), "review_restore", ()),
        ("review_submit", (), "review_submit", ()),
        ("review_rebase", (), "review_rebase", ()),
    ],
)
def test_review_batch_calls_gerrit_and_refreshes_once(app, method_name, extra_args, gerrit_method, gerrit_args):
    app._start_refresh = MagicMock()
    add(app, 101, current_revision="rev1")
    add(app, 202, instance="staging", current_revision="rev2")

    getattr(app, method_name)(idx(1, 2), *extra_args)

    assert app.gerrit_comm.calls == [
        (gerrit_method, (app.config.default_instance, "rev1", *gerrit_args)),
        (gerrit_method, (app.config.instances[1], "rev2", *gerrit_args)),
    ]
    assert "2 changes" in app.status_msg
    assert "green" in app.status_msg
    app._start_refresh.assert_called_once()


def test_review_batch_aggregates_partial_failures_and_refreshes_once(app):
    app._start_refresh = MagicMock()
    add(app, 101, current_revision="bad")
    add(app, 202, current_revision="good")
    responses = iter([{"error": "permission denied"}, {"success": True}])

    def review_submit(instance, revision):
        app.gerrit_comm._record("review_submit", instance, revision)
        return next(responses)

    app.gerrit_comm.review_submit = review_submit

    app.review_submit(idx(1, 2))

    assert [args[1] for name, args in app.gerrit_comm.calls if name == "review_submit"] == ["bad", "good"]
    assert "1 of 2" in app.status_msg
    assert "#101" in app.status_msg
    assert "permission denied" in app.status_msg
    assert "yellow" in app.status_msg
    app._start_refresh.assert_called_once()


def test_review_automerge_batch_reports_guard_failure_without_blocking_valid_change(app):
    app._start_refresh = MagicMock()
    add(app, 101, current_revision="rev1", submitted=True)
    add(app, 202, current_revision="rev2")

    app.review_set_automerge(idx(1, 2))

    assert app.gerrit_comm.calls == [("review_set_automerge", (app.config.default_instance, "rev2"))]
    assert "1 of 2" in app.status_msg
    assert "#101" in app.status_msg
    assert "already submitted" in app.status_msg
    assert "yellow" in app.status_msg
    app._start_refresh.assert_called_once()


def test_review_batch_all_failures_reports_every_error_without_refresh(app):
    app._start_refresh = MagicMock()
    add(app, 101)
    add(app, 202, instance="retired", current_revision="unknown")

    app.review_rebase(idx(1, 2))

    assert not app.gerrit_comm.called("review_rebase")
    assert "0 of 2" in app.status_msg
    assert "#101" in app.status_msg
    assert "#202" in app.status_msg
    assert "red" in app.status_msg
    app._start_refresh.assert_not_called()


def test_review_batch_escapes_rich_markup_in_gerrit_errors(app):
    app._start_refresh = MagicMock()
    app.gerrit_comm.review_response = {"error": "[red]rejected[/red]"}
    add(app, 101, current_revision="rev1")

    app.review_submit(idx(1))

    assert r"\[red]rejected\[/red]" in app.status_msg
    assert "[red]rejected[/red]" not in app.status_msg
    assert app.status_msg.startswith("[red]")
    assert app.status_msg.endswith("[/red]")
    app._start_refresh.assert_not_called()


@pytest.mark.parametrize("score", [-3, 3])
def test_review_code_review_rejects_out_of_range_score(app, score):
    app._start_refresh = MagicMock()
    add(app, 101, current_revision="rev1")

    app.review_code_review(idx(1), score)

    assert not app.gerrit_comm.called("review_code_review")
    assert f"Score out of range: {score}" in app.status_msg
    assert "red" in app.status_msg
    app._start_refresh.assert_not_called()


# --- gerrit JSON -> model mapping ---


def test_store_result_maps_query_dict(app):
    # TC-114
    ch = add(app, 123)
    data = {
        "subject": "Fix the bug",
        "project": "myproj",
        "url": "https://gerrit.example.com/123",
        "currentPatchSet": {
            "revision": "deadbeef",
            "number": 4,
            "approvals": [{"type": "Code-Review", "value": "2", "by": {"name": "Alice"}}],
        },
    }

    _store_result(ch, data, app.cache, app.plugin_manager, source=app.config.default_instance)

    assert ch.subject == "Fix the bug"
    assert ch.project == "myproj"
    assert ch.url == "https://gerrit.example.com/123"
    assert ch.current_revision == "deadbeef"
    assert ch.current_patchset_number == 4
    assert len(ch.approvals) == 1
    assert ch.approvals[0].label == "Code-Review"
    assert ch.approvals[0].value == "2"
    assert ch.approvals[0].by == "Alice"


def test_store_result_clears_waiting_when_first_approval_arrives(app):
    ch = add(app, 123, waiting=True)
    app.plugin_manager.emit = MagicMock()
    no_approvals = {"currentPatchSet": {"approvals": []}}
    first_approval = {
        "currentPatchSet": {"approvals": [{"type": "Code-Review", "value": "2", "by": {"name": "Alice"}}]}
    }

    _store_result(ch, no_approvals, app.cache, app.plugin_manager, source=app.config.default_instance)
    _store_result(ch, first_approval, app.cache, app.plugin_manager, source=app.config.default_instance)

    assert ch.waiting is False
    app.plugin_manager.emit.assert_any_call("status_changed", ch.instance, ch.id, ("waiting", False))


def test_store_result_derives_status_flags(app):
    # TC-115
    abandoned = add(app, 1)
    _store_result(
        abandoned,
        {"status": "ABANDONED", "currentPatchSet": {}},
        app.cache,
        app.plugin_manager,
        source=app.config.default_instance,
    )
    assert abandoned.abandoned is True

    submitted = add(app, 2)
    _store_result(
        submitted,
        {"currentPatchSet": {"approvals": [{"type": "SUBM", "value": "1", "by": {"name": "x"}}]}},
        app.cache,
        app.plugin_manager,
        source=app.config.default_instance,
    )
    assert submitted.submitted is True

    wip = add(app, 3)
    _store_result(
        wip, {"wip": True, "currentPatchSet": {}}, app.cache, app.plugin_manager, source=app.config.default_instance
    )
    assert wip.is_wip is True


def test_store_result_records_error(app):
    # TC-116
    ch = add(app, 1, subject="kept")
    _store_result(ch, {"error": "not found"}, app.cache, app.plugin_manager, source=app.config.default_instance)

    assert ch.error == "not found"
    assert ch.subject == "kept"  # other fields untouched


def test_last_comment_returns_last_or_none(app):
    # TC-117 — accessor used by the input layer's edit-last prefill
    add(app, 1, comments=["one", "two"])
    add(app, 2)  # no comments

    assert app.last_comment(idx(1)) == "two"
    assert app.last_comment(idx(2)) is None


# --- concurrent persistence & reload ---


@pytest.fixture
def background_approval(app, fake_gerrit) -> None:
    install_comment_catcher(app, initialize=True)
    fake_gerrit.query_response = {
        "currentPatchSet": {
            "number": 1,
            "approvals": [{"type": "Verified", "value": "+1", "by": {"name": "CI"}}],
        },
    }
    fake_gerrit.comments_response = [{"message": "gate started https://ci.example/1"}]


@pytest.mark.parametrize("poll", [False, True], ids=["save", "external-poll"])
def test_approval_and_plugin_note_during_write_survive_next_save(
    app: App, monkeypatch: pytest.MonkeyPatch, background_approval: None, poll: bool
) -> None:
    change = add(app, 1, waiting=True)
    assert app.changes.save_changes()
    app.add_comment(idx(1), "local note")
    if poll:
        app.changes.path.write_text(
            json.dumps([{"number": 1, "instance": "prod", "waiting": True}, {"number": 2, "instance": "prod"}])
        )

    write_json = changes_module.write_json
    with ThreadPoolExecutor(max_workers=1) as background:

        def write_during_refresh(path: Path, data: list[dict] | dict) -> None:
            background.submit(app.query_active_changes).result(timeout=2)
            write_json(path, data)

        with monkeypatch.context() as patches:
            patches.setattr(changes_module, "write_json", write_during_refresh)
            save = app.reload_config if poll else app.changes.save_changes
            assert save()

    assert app.changes.get_all()[0] is change
    assert not change.waiting
    assert change.comments == ["local note", "Gate started at https://ci.example/1"]
    assert app.changes.has_any_modified_changes()
    assert app.changes.save_changes()
    expected = [{"number": 1, "instance": "prod", "comments": ["local note", "Gate started at https://ci.example/1"]}]
    if poll:
        expected.append({"number": 2, "instance": "prod"})
    assert json.loads(app.changes.path.read_text()) == expected


def test_approval_and_plugin_note_during_external_read_survive_poll(
    app: App, monkeypatch: pytest.MonkeyPatch, background_approval: None
) -> None:
    change = add(app, 1, waiting=True)
    assert app.changes.save_changes()
    app.changes.path.write_text(
        json.dumps(
            [
                {"number": 1, "instance": "prod", "waiting": True, "comments": ["disk note"]},
                {"number": 2, "instance": "prod"},
            ]
        )
    )
    read_changes = changes_module._read_changes
    with ThreadPoolExecutor(max_workers=1) as background:

        def read_during_refresh(path: Path) -> tuple[list[TrackedChange], tuple[int, int, int]]:
            entries = read_changes(path)
            background.submit(app.query_active_changes).result(timeout=2)
            return entries

        with monkeypatch.context() as patches:
            patches.setattr(changes_module, "_read_changes", read_during_refresh)
            assert app.reload_config()

    assert app.changes.get_all()[0] is change
    assert not change.waiting
    assert change.comments == ["disk note", "Gate started at https://ci.example/1"]
    app.changes.save_changes()
    assert json.loads(app.changes.path.read_text()) == [
        {"number": 1, "instance": "prod", "comments": ["disk note", "Gate started at https://ci.example/1"]},
        {"number": 2, "instance": "prod"},
    ]


def test_comment_catcher_note_survives_poll_after_the_plugin_releases_unmatched_row(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin = install_comment_catcher(app, initialize=True)
    original = ref(add(app, 42, comments=["base"]))
    add(app, 42, comments=["base"])
    assert app.changes.save_changes()
    fetching = Event()
    release_fetch = Event()

    def blocked_fetch(_instance: GerritInstance, _change_id: str) -> list[dict[str, object]]:
        fetching.set()
        assert release_fetch.wait(timeout=3)
        return [{"message": "gate started https://ci.example/1"}]

    monkeypatch.setattr(app.gerrit_comm, "query_change_comments", blocked_fetch)
    duplicate = {"number": 42, "instance": "prod", "comments": ["base"]}
    edited = {**duplicate, "comments": ["disk edit"]}
    with ThreadPoolExecutor(max_workers=1) as background:
        approval = ApprovalEntry("Verified", "+1", "CI")
        finished = background.submit(plugin.on_new_approval, ChangeIdentifier(42, "prod"), approval)
        try:
            assert fetching.wait(timeout=3)
            app.changes.path.write_text(json.dumps([edited, duplicate]))
            assert app.reload_config()
            assert original() is not None
            assert all(ch is not original() for ch in app.changes.get_all())
        finally:
            release_fetch.set()
        finished.result(timeout=3)

    assert app.changes.save_changes()
    assert json.loads(app.changes.path.read_text()) == [
        edited,
        duplicate,
        {**duplicate, "comments": ["base", "Gate started at https://ci.example/1"]},
    ]


@pytest.mark.usefixtures("live_runtime")
@pytest.mark.parametrize("external_edit", [False, True], ids=["save", "external-poll"])
def test_remapped_endpoint_clears_metadata_on_recovered_plugin_row(
    app: App, monkeypatch: pytest.MonkeyPatch, external_edit: bool
) -> None:
    plugin = install_comment_catcher(app, initialize=True)
    original = ref(add(app, 42, comments=["base"]))
    add(app, 42, comments=["base"])
    assert app.changes.save_changes()
    app.gerrit_comm.query_response = {
        "subject": "Original server's change",
        "currentPatchSet": {"revision": "old-revision"},
    }
    app.query_active_changes()
    fetching = Event()
    release_fetch = Event()

    def blocked_fetch(instance: GerritInstance, change_id: str) -> list[dict[str, object]]:
        assert (instance.host, change_id) == ("gerrit.example.com", "42")
        fetching.set()
        assert release_fetch.wait(timeout=3)
        return [{"message": "gate started https://ci.example/1"}]

    monkeypatch.setattr(app.gerrit_comm, "query_change_comments", blocked_fetch)
    duplicate = {"number": 42, "instance": "prod", "comments": ["base"]}
    edited = {**duplicate, "comments": ["disk edit"]}
    with ThreadPoolExecutor(max_workers=1) as background:
        approval = ApprovalEntry("Verified", "+1", "CI")
        finished = background.submit(plugin.on_new_approval, ChangeIdentifier(42, "prod"), approval)
        try:
            assert fetching.wait(timeout=3)
            app.changes.path.write_text(json.dumps([edited, duplicate]))
            assert app.reload_config()
            assert original() is not None
            assert all(ch is not original() for ch in app.changes.get_all())

            path = app.config.path
            path.write_text(path.read_text().replace("gerrit.example.com", "replacement.example.com"))
            assert app.reload_config(force=True)
            assert all(ch is not original() for ch in app.changes.get_all())
        finally:
            release_fetch.set()
        finished.result(timeout=3)

    disk_rows = [edited, duplicate]
    if external_edit:
        # A later poll can also create fresh occurrences of the same cached alias/number.
        disk_rows.append({**duplicate, "comments": ["Later duplicate"]})
        app.changes.path.write_text(json.dumps(disk_rows))
        assert app.reload_config()
    else:
        assert app.changes.save_changes()

    comments = ["base", "Gate started at https://ci.example/1"]
    assert json.loads(app.changes.path.read_text()) == [*disk_rows, {**duplicate, "comments": comments}]
    assert app.changes.get_all()[-1] is original()
    with LiveBoard(app.changes.path) as owner:
        app._live_board = owner
        app.build()
        owner.publish(app._pending_live_rows)
        rows = lookup_rows(app.changes.path)

    assert rows[-1]["comments"] == comments
    for row in rows:
        assert (row["ssh_endpoint"], row["subject"], row["current_revision"]) == (
            ["replacement.example.com", "22"],
            None,
            None,
        )


@pytest.mark.parametrize("during", ["read", "lock"])
def test_approval_clears_waiting_even_when_disk_matches_the_pending_toggle(
    app: App, monkeypatch: pytest.MonkeyPatch, background_approval: None, during: str
) -> None:
    change = add(app, 1)
    assert app.changes.save_changes()
    app.toggle_waiting(idx(1))
    app.changes.path.write_text(json.dumps([{"number": 1, "instance": "prod", "waiting": True}]))
    read_changes = changes_module._read_changes
    lock_file = changes_module.lock_file

    def read_during_approval(path: Path) -> tuple[list[TrackedChange], tuple[int, int, int]]:
        entries = read_changes(path)
        app.query_active_changes()
        return entries

    @contextmanager
    def lock_during_approval(path: Path) -> Iterator[Path]:
        with lock_file(path) as target:
            app.query_active_changes()
            yield target

    if during == "read":
        monkeypatch.setattr(changes_module, "_read_changes", read_during_approval)
    else:
        monkeypatch.setattr(changes_module, "lock_file", lock_during_approval)

    assert app.reload_config()
    assert not change.waiting
    assert change.comments == ["Gate started at https://ci.example/1"]
    assert json.loads(app.changes.path.read_text()) == [
        {"number": 1, "instance": "prod", "comments": ["Gate started at https://ci.example/1"]}
    ]


def test_quit_preserves_external_restore_before_next_poll(config: AppConfig) -> None:
    config.changes_path.write_text(
        json.dumps([{"number": 1, "instance": "prod", "deleted": True, "comments": ["saved note"]}])
    )
    app = App(config)
    restored = [{"number": 1, "instance": "prod", "deleted": False, "comments": ["saved note", "restore note"]}]
    config.changes_path.write_text(json.dumps(restored))

    app.quit()
    app.changes.save_changes()

    assert [(ch.number, ch.deleted, ch.comments) for ch in app.changes.get_all()] == [
        (1, False, ["saved note", "restore note"])
    ]
    assert json.loads(config.changes_path.read_text()) == [
        {"number": 1, "instance": "prod", "comments": ["saved note", "restore note"]}
    ]


def test_reload_config_merges_local_edit_with_external_add_and_reports_reload(app, config):
    ch = add(app, 1)
    assert app.changes.save_changes() is True
    ch.waiting = True

    config.changes_path.write_text(
        json.dumps([{"number": 1, "instance": "prod"}, {"number": 2, "instance": "prod"}], indent=2) + "\n"
    )
    future = os.stat(config.changes_path).st_mtime + 10
    os.utime(config.changes_path, (future, future))

    assert app.reload_config() is True
    assert [(c.number, c.waiting) for c in app.changes.get_all()] == [(1, True), (2, False)]
    assert json.loads(config.changes_path.read_text()) == [
        {"number": 1, "instance": "prod", "waiting": True},
        {"number": 2, "instance": "prod"},
    ]


def test_reload_config_saves_local_edit_without_reloading_when_disk_unchanged(app, config):
    ch = add(app, 1)
    assert app.changes.save_changes() is True
    ch.waiting = True

    assert app.reload_config() is False
    assert json.loads(config.changes_path.read_text()) == [{"number": 1, "instance": "prod", "waiting": True}]


def test_reload_config_reports_error_instead_of_crashing_on_corrupt_changes_file(app, config):
    ch = add(app, 1)
    assert app.changes.save_changes() is True
    ch.waiting = True

    config.changes_path.write_text("{corrupt")
    future = os.stat(config.changes_path).st_mtime + 10
    os.utime(config.changes_path, (future, future))

    assert app.reload_config() is False
    assert "Config error:" in app.status_msg
    assert ch.waiting is True
    assert app.changes.has_any_modified_changes() is True


def test_pending_editor_flushes_local_changes_before_editing_changes_file(app, config, monkeypatch):
    ch = add(app, 1)
    assert app.changes.save_changes() is True
    ch.waiting = True
    app.pending_editor = "changes"

    seen_before_edit = []

    def fake_editor(target):
        assert target == "changes"
        seen_before_edit.extend(json.loads(config.changes_path.read_text()))
        config.changes_path.write_text(
            json.dumps([*seen_before_edit, {"number": 2, "instance": "prod"}], indent=2) + "\n"
        )

    monkeypatch.setattr(app, "_run_editor", fake_editor)
    live = MagicMock()

    app._check_pending_editor(live)

    assert seen_before_edit == [{"number": 1, "instance": "prod", "waiting": True}]
    assert [(c.number, c.waiting) for c in app.changes.get_all()] == [(1, True), (2, False)]


def test_run_shutdown_shuts_down_plugins_when_final_save_fails(app, config, monkeypatch):
    ch = add(app, 1)
    assert app.changes.save_changes() is True
    ch.waiting = True
    config.changes_path.write_text("{corrupt")
    future = os.stat(config.changes_path).st_mtime + 10
    os.utime(config.changes_path, (future, future))

    app.running = False
    shutdown_spy = MagicMock()
    monkeypatch.setattr(app.plugin_manager, "shutdown", shutdown_spy)
    monkeypatch.setattr("gcd.tui.app.Thread", MagicMock())
    monkeypatch.setattr("gcd.tui.app.Live", MagicMock())

    app.run()

    shutdown_spy.assert_called_once()


@pytest.mark.parametrize("followup_fails", [False, True], ids=["saved", "write-error"])
def test_run_shutdown_saves_edits_from_first_write_with_a_cutoff(
    app: App, monkeypatch: pytest.MonkeyPatch, followup_fails: bool
) -> None:
    change = add(app, 1, waiting=True)
    late_change = add(app, 2, waiting=True)
    assert app.changes.save_changes()
    change.comments = ["local note"]
    app.running = False
    monkeypatch.setattr("gcd.tui.app.Thread", MagicMock())
    monkeypatch.setattr("gcd.tui.app.Live", MagicMock())
    write_json = changes_module.write_json
    writes = 0

    def write_during_shutdown(path: Path, data: list[dict] | dict) -> None:
        nonlocal writes
        writes += 1
        if writes == 1:
            with app.changes.state_lock:
                change.waiting = False
                change.comments.append("background note")
        else:
            _store_result(
                late_change,
                {"currentPatchSet": {"approvals": [{"type": "Verified", "value": "+1", "by": {"name": "CI"}}]}},
                app.cache,
                app.plugin_manager,
                source=app.config.default_instance,
            )
            if followup_fails:
                raise OSError("follow-up write failed")
        write_json(path, data)

    monkeypatch.setattr(changes_module, "write_json", write_during_shutdown)
    app.run()

    assert writes == 2
    assert late_change.waiting
    if followup_fails:
        assert "follow-up write failed" in app.exit_msg
        assert app.changes.has_any_modified_changes()
    else:
        assert not app.exit_msg
        assert not app.changes.has_any_modified_changes()
        assert json.loads(app.changes.path.read_text()) == [
            {"number": 1, "instance": "prod", "comments": ["local note", "background note"]},
            {"number": 2, "instance": "prod", "waiting": True},
        ]
