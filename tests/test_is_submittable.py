import json
from collections.abc import Callable
from pathlib import Path

import pytest

from gcd.core.changes import Changes
from gcd.core.config import AppConfig
from gcd.core.models import ChangeIdentifier
from gcd.core.ssh import SshResult
from gcd.tui.app import App

CHANGE = ChangeIdentifier(42, "prod")
PROD = "gerrit.example.com"
READY = "READY TO SUBMIT"
REVIEW = ("Code-Review", "2")


class GerritReplies:
    def __init__(self) -> None:
        self.votes: list[tuple[str, str]] = [REVIEW]
        self.review_username: str | None = None
        self.revision: str | None = "abc"
        self.match: str | None = "abc"
        self.status = "NEW"
        self.wip = False
        self.check_error = False
        self.invalid_encoding = False
        self.refresh_error = False
        self.during_check: Callable[[], None] | None = None
        self.checked_hosts: list[str] = []

    def __call__(self, command: list[str]) -> SshResult:
        assert command[6] == "query", f"Unexpected Gerrit request: {command}"
        if "is:submittable" in command[-1]:
            assert "change:42 " in command[-1]
            self.checked_hosts.append(command[4])
            if self.during_check is not None:
                self.during_check()
            if self.check_error:
                return SshResult(False, duration=0.1, msg="connection failed")
            if self.invalid_encoding:
                b"\xff".decode("utf-8")
            rows = [{"number": 42, "currentPatchSet": {"revision": self.match}}] if self.match else []
        else:
            if self.refresh_error:
                return SshResult(False, duration=0.1, msg="refresh failed")
            approvals = []
            for label, value in self.votes:
                voter = {"name": label}
                if label == "Code-Review" and self.review_username:
                    voter["username"] = self.review_username
                approvals.append({"type": label, "value": value, "by": voter})
            rows = [
                {
                    "number": 42,
                    "status": self.status,
                    "wip": self.wip,
                    "currentPatchSet": {"revision": self.revision, "number": 1, "approvals": approvals},
                }
            ]
        records = [*rows, {"type": "stats", "rowCount": len(rows)}]
        return SshResult(True, duration=0.1, data="\n".join(json.dumps(record) for record in records))


type OpenDashboard = Callable[[], tuple[App, GerritReplies]]


@pytest.fixture
def board(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> OpenDashboard:
    prod = f'host = "{PROD}"'
    config_path.write_text(config_path.read_text().replace(prod, prod + '\nplugins_enabled = ["is_submittable"]'))
    config_path.with_name("changes.json").write_text(
        json.dumps([{"number": 42, "instance": "prod", "comments": ["#keep"]}, {"number": 42, "instance": "staging"}])
    )

    def open_dashboard() -> tuple[App, GerritReplies]:
        app = App(AppConfig(config_path))
        replies = GerritReplies()
        monkeypatch.setattr(app.gerrit_comm.ssh_communication, "execute_ssh_request", replies)
        app.plugin_manager.init()
        return app, replies

    return open_dashboard


def test_ready_note_is_local_and_limited_to_the_enabled_instance(board: OpenDashboard) -> None:
    app, replies = board()
    replies.votes.append(("Verified", "1"))

    app._bg_refresh()

    assert replies.checked_hosts == [PROD]
    assert app.changes.by_id(CHANGE).comments == ["#keep", READY]
    assert app.changes.by_id(ChangeIdentifier(42, "staging")).comments == []


@pytest.mark.parametrize("label", ["Verified", "verified-Zuul", "CI-Verified"])
def test_any_negative_verification_prevents_a_readiness_check(board: OpenDashboard, label: str) -> None:
    app, replies = board()
    replies.votes.extend(((label, "-2"), ("other-Verified", "1")))

    app._bg_refresh()

    assert replies.checked_hosts == []
    assert app.changes.by_id(CHANGE).comments == ["#keep"]


def test_removing_the_last_negative_vote_triggers_a_check(board: OpenDashboard) -> None:
    app, replies = board()
    replies.votes = [("Verified", "-1")]
    app._bg_refresh()
    assert replies.checked_hosts == []

    replies.votes.clear()
    app._bg_refresh()

    assert replies.checked_hosts == [PROD]
    assert app.changes.by_id(CHANGE).comments == ["#keep", READY]


def test_unchanged_approvals_need_no_check_even_in_a_different_order_or_after_restart(board: OpenDashboard) -> None:
    app, replies = board()
    app._bg_refresh()
    assert replies.checked_hosts == [PROD]
    replies.votes.append(("Verified", "1"))
    app._bg_refresh()
    replies.checked_hosts.clear()
    replies.votes.reverse()
    app._bg_refresh()
    assert replies.checked_hosts == []

    app.cache.save_file()
    restarted, replies = board()
    replies.votes.append(("Verified", "1"))
    restarted._bg_refresh()

    assert replies.checked_hosts == []


def test_different_voter_with_the_same_name_triggers_a_check_after_restart(board: OpenDashboard) -> None:
    app, replies = board()
    replies.review_username = "first-reviewer"
    replies.match = None
    app._bg_refresh()
    assert replies.checked_hosts == [PROD]
    app.cache.save_file()

    restarted, replies = board()
    replies.review_username = "first-reviewer"
    restarted._bg_refresh()
    assert replies.checked_hosts == []

    replies.review_username = "second-reviewer"
    restarted._bg_refresh()
    assert replies.checked_hosts == [PROD]
    assert restarted.changes.by_id(CHANGE).comments == ["#keep", READY]


def test_legacy_cached_vote_with_the_same_name_and_value_does_not_repeat_the_check(board: OpenDashboard) -> None:
    app, replies = board()
    app._bg_refresh()
    assert replies.checked_hosts == [PROD]
    app.cache.save_file()

    restarted, replies = board()
    replies.review_username = "first-reviewer"
    restarted._bg_refresh()
    assert replies.checked_hosts == []


@pytest.mark.parametrize("condition", ["MERGED", "ABANDONED", "wip", "disabled", "deleted", "unknown revision"])
def test_ineligible_changes_are_not_checked(board: OpenDashboard, condition: str) -> None:
    app, replies = board()
    change = app.changes.by_id(CHANGE)
    if condition == "wip":
        replies.wip = True
    elif condition == "disabled":
        change.disabled = True
    elif condition == "deleted":
        change.deleted = True
    elif condition == "unknown revision":
        replies.revision = None
    else:
        replies.status = condition

    app._bg_refresh(include_disabled=True)

    assert replies.checked_hosts == []
    assert change.comments == ["#keep"]


@pytest.mark.parametrize("match", [None, "older-revision"])
def test_note_requires_a_positive_result_for_the_current_revision(board: OpenDashboard, match: str | None) -> None:
    app, replies = board()
    replies.match = match

    app._bg_refresh()

    assert replies.checked_hosts == [PROD]
    assert app.changes.by_id(CHANGE).comments == ["#keep"]


def test_failed_refresh_does_not_trigger_a_check(board: OpenDashboard) -> None:
    app, replies = board()
    replies.refresh_error = True

    app._bg_refresh()

    assert replies.checked_hosts == []
    assert app.changes.by_id(CHANGE).comments == ["#keep"]


@pytest.mark.parametrize("invalid_encoding", [False, True])
def test_failed_readiness_check_logs_and_allows_retry(
    board: OpenDashboard, caplog: pytest.LogCaptureFixture, invalid_encoding: bool
) -> None:
    app, replies = board()
    replies.check_error = not invalid_encoding
    replies.invalid_encoding = invalid_encoding
    app._bg_refresh()
    assert app.changes.by_id(CHANGE).comments == ["#keep"]
    assert "[is_submittable:prod]" in caplog.text
    assert "change 42" in caplog.text
    assert ("codec can't decode" if invalid_encoding else "connection failed") in caplog.text

    replies.check_error = False
    replies.invalid_encoding = False
    replies.votes = [("Code-Review", "1")]
    app._bg_refresh()

    assert app.changes.by_id(CHANGE).comments == ["#keep", READY]


@pytest.mark.parametrize("update", ["endpoint", "revision", "votes", "replace", "disable"])
def test_in_flight_result_cannot_add_a_note_to_a_changed_entry(board: OpenDashboard, update: str) -> None:
    app, replies = board()
    change = app.changes.by_id(CHANGE)

    def update_dashboard() -> None:
        if update == "endpoint":
            path = app.config.path
            path.write_text(path.read_text().replace(PROD, "gerrit-new.example.com"))
            assert app.reload_config(force=True)
        elif update == "revision":
            change.current_revision = "new-revision"
        elif update == "votes":
            change.approvals = []
        elif update == "replace":
            app.config.changes_path.write_text("[]")
            assert app.reload_config(force=True)
            app.config.changes_path.write_text('[{"number": 42, "instance": "prod"}]')
            assert app.reload_config(force=True)
        else:
            change.disabled = True

    replies.during_check = update_dashboard
    app._bg_refresh()

    assert replies.checked_hosts == [PROD]
    assert READY not in change.comments
    assert READY not in app.changes.by_id(CHANGE).comments


def test_one_saved_note_survives_restart_and_a_later_negative_vote(board: OpenDashboard) -> None:
    app, replies = board()
    app._bg_refresh()
    replies.votes.append(("Verified", "1"))
    app._bg_refresh()
    assert replies.checked_hosts == [PROD, PROD]
    assert app.changes.save_changes()
    app.cache.save_file()

    restarted, replies = board()
    assert restarted.changes.by_id(CHANGE).comments == ["#keep", READY]
    replies.votes.append(("Verified", "-1"))
    restarted._bg_refresh()
    assert replies.checked_hosts == []
    assert restarted.changes.by_id(CHANGE).comments == ["#keep", READY]

    restarted.changes.by_id(CHANGE).comments.remove(READY)
    replies.votes = [REVIEW]
    restarted._bg_refresh()
    assert restarted.changes.by_id(CHANGE).comments == ["#keep", READY]


def test_save_merges_a_concurrent_readiness_note_without_losing_other_comments(board: OpenDashboard) -> None:
    app, _ = board()
    other_writer = Changes(app.config.changes_path)
    app._bg_refresh()
    assert app.changes.by_id(CHANGE).comments == ["#keep", READY]

    other_writer.by_id(CHANGE).comments.extend([READY, "#other", "repeat", "repeat"])
    assert other_writer.save_changes()
    app.changes.by_id(CHANGE).comments.append("local note")
    assert app.changes.save_changes()

    saved = Changes(app.config.changes_path).by_id(CHANGE)
    assert saved.comments == ["#keep", READY, "#other", "repeat", "repeat", "local note"]
