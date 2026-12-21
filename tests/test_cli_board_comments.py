import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from gcd.core.live_board import LiveBoard
from gcd.core.models import TrackedChange
from gcd.core.ssh import SSHCommunication, SshResult
from gcd.tui.app import main

PROD = "gerrit.example.com"
STAGING = "gerrit-staging.example.com"
CHANGE = {"number": 12345}


@pytest.fixture
def ssh_responses(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, dict | str | None]], list[tuple[str, bool]]]:
    def install(responses: dict[str, dict | str | None]) -> list[tuple[str, bool]]:
        calls: list[tuple[str, bool]] = []

        def execute(_self: SSHCommunication, command: list[str]) -> SshResult:
            host = command[4]
            assert "change:12345" in command
            includes_comments = "--comments" in command
            assert ("--patch-sets" in command) == includes_comments
            calls.append((host, includes_comments))
            response = responses[host]
            if isinstance(response, str):
                return SshResult(False, 0.1, msg=response)
            rows = [] if response is None else [response]
            rows.append({"type": "stats", "rowCount": len(rows)})
            return SshResult(True, 0.1, data="\n".join(json.dumps(row) for row in rows))

        monkeypatch.setattr(SSHCommunication, "execute_ssh_request", execute)
        return calls

    return install


@pytest.fixture(autouse=True)
def live_rows(app, live_runtime):
    app.changes.append(TrackedChange(12345, "prod", comments=["#local"]))
    app.changes.append(TrackedChange(12345, "staging"))
    with LiveBoard(app.changes.path) as owner:
        app._live_board = owner
        app.build()
        owner.publish(app._pending_live_rows)
        yield


def _invoke(monkeypatch: pytest.MonkeyPatch, config_path: Path, *args: str) -> int:
    monkeypatch.setattr(sys, "argv", ["gcd", "--config", str(config_path), "board", *args])
    with pytest.raises(SystemExit) as exit_info:
        main()
    assert isinstance(exit_info.value.code, int)
    return exit_info.value.code


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        ("--comments", ["Patch Set 3: current", "current inline"]),
        ("--comments-all", ["Patch Set 1: old", "Patch Set 3: current", "unassigned", "old inline", "current inline"]),
    ],
)
def test_comment_scope(monkeypatch, config_path, capsys, ssh_responses, flag, expected) -> None:
    response = {
        **CHANGE,
        "currentPatchSet": {"number": "3"},
        "comments": [{"message": text} for text in ("Patch Set 1: old", "Patch Set 3: current", "unassigned")],
        "patchSets": [
            {"number": "1", "comments": [{"message": "old inline"}]},
            {"number": "3", "comments": [{"message": "current inline"}]},
        ],
    }
    ssh_responses({PROD: response})
    assert _invoke(monkeypatch, config_path, "1", flag, "--json") == 0
    assert [entry["message"] for entry in json.loads(capsys.readouterr().out)[0]["gerrit_comments"]] == expected


def test_current_comments_text_excludes_old_patch_set(monkeypatch, config_path, capsys, ssh_responses) -> None:
    ssh_responses(
        {
            PROD: {
                **CHANGE,
                "currentPatchSet": {"number": 2},
                "comments": [{"message": "Patch Set 1: old review"}, {"message": "Patch Set 2: new review"}],
                "patchSets": [
                    {"number": 1, "comments": [{"message": "old inline"}]},
                    {"number": 2, "comments": [{"message": "new inline"}]},
                ],
            }
        }
    )
    assert _invoke(monkeypatch, config_path, "1", "--comments") == 0
    output = capsys.readouterr().out
    assert "new review" in output and "new inline" in output
    assert "old review" not in output and "old inline" not in output


def test_current_comments_missing_patch_set_reports_error(monkeypatch, config_path, capsys, ssh_responses) -> None:
    ssh_responses({PROD: {**CHANGE, "comments": [{"message": "Patch Set 1: review"}]}})
    assert _invoke(monkeypatch, config_path, "1", "--comments", "--json") == 1
    assert "current patch set" in json.loads(capsys.readouterr().out)[0]["gerrit_comments_error"]


@pytest.mark.parametrize(("index", "host"), [("2", STAGING), ("1", PROD)])
def test_comments_use_only_the_instance_at_the_live_index(
    monkeypatch, config_path, capsys, ssh_responses, index, host
) -> None:
    calls = ssh_responses({PROD: CHANGE, STAGING: CHANGE})

    assert _invoke(monkeypatch, config_path, index, "--comments") == 0
    assert "No published comments." in capsys.readouterr().out
    assert calls == [(host, True)]


def test_comments_do_not_treat_gerrit_number_as_a_selector(monkeypatch, config_path, capsys, ssh_responses) -> None:
    calls = ssh_responses({})
    assert _invoke(monkeypatch, config_path, "12345", "--comments") == 1
    out, err = capsys.readouterr()
    assert not out
    assert "not assigned" in err
    assert not calls


def test_comments_reject_a_different_endpoint_for_the_same_live_instance(
    monkeypatch, config_path, capsys, ssh_responses
) -> None:
    other = config_path.with_name("other.toml")
    other.write_text(config_path.read_text().replace(STAGING, PROD))
    calls = ssh_responses({PROD: CHANGE})
    assert _invoke(monkeypatch, other, "2", "--comments", "--json") == 1
    out, err = capsys.readouterr()
    assert "endpoint" in err
    assert json.loads(out)[0]["number"] == 12345
    assert not calls


@pytest.mark.parametrize(
    "args",
    [
        ("comments", "12345"),
        ("1", "--comments", "--reload"),
        ("--config", "--comments"),
        ("--comments-all",),
        ("1", "--comments", "--comments-all"),
    ],
)
def test_comments_rejects_invalid_cli_syntax(monkeypatch, config_path, ssh_responses, args) -> None:
    calls = ssh_responses({})

    assert _invoke(monkeypatch, config_path, *args) == 2
    assert not calls


@pytest.mark.parametrize(
    ("index", "config_state", "diagnostic"),
    [
        ("2", "retired instance", "staging"),
        ("1", "no instances", "No Gerrit instances configured"),
        ("1", "missing", "Config file not found"),
    ],
)
def test_comments_reports_config_errors_on_stderr(
    monkeypatch, config_path, capsys, ssh_responses, index, config_state, diagnostic
) -> None:
    if config_state == "missing":
        config_path = config_path.with_name("missing.toml")
    elif config_state == "no instances":
        config_path.write_text("[config]\n")
    else:
        config_path.write_text(config_path.read_text().split("[instance.staging]", 1)[0])
    calls = ssh_responses({})

    assert _invoke(monkeypatch, config_path, index, "--comments", "--json") == 1
    out, err = capsys.readouterr()
    if config_state == "retired instance":
        assert diagnostic in json.loads(out)[0]["gerrit_comments_error"]
    else:
        assert not out
    assert diagnostic in err
    assert not calls


@pytest.mark.parametrize("file_line", [{}, {"line": 0}])
def test_comments_text_and_json_show_the_same_discussion(
    monkeypatch, config_path, capsys, ssh_responses, file_line
) -> None:
    message = "[bold]literal[/bold]\nsecond line"
    older = {
        "number": "1",
        "comments": [{"id": "a", "file": "old.py", "line": 7, "message": "same text", "reviewer": {"name": "Bob"}}],
    }
    newer = {"number": 3, "comments": [{"id": "b", "file": "new.py", "message": "same text", **file_line}]}
    response = {
        **CHANGE,
        "comments": [{"timestamp": 1700000000, "message": message, "reviewer": {"name": "Alice"}}],
        "patchSets": [newer, older],
        "currentPatchSet": newer,
    }
    ssh_responses({PROD: response})
    state_paths = [config_path.with_name(name) for name in ("changes.json", "cache.json")]
    before = [path.read_bytes() for path in state_paths]

    assert _invoke(monkeypatch, config_path, "1", "--comments-all", "--json") == 0
    out, err = capsys.readouterr()
    assert not err
    (record,) = json.loads(out)
    assert (record["instance"], record["number"], record["indices"], record["comments"]) == (
        "prod",
        12345,
        [1],
        ["#local"],
    )
    assert record["gerrit_comments"] == [
        {"kind": "message", "message": message, "reviewer": {"name": "Alice"}, "timestamp": 1700000000},
        {
            "kind": "inline",
            "id": "a",
            "file": "old.py",
            "line": 7,
            "patch_set": 1,
            "message": "same text",
            "reviewer": {"name": "Bob"},
        },
        {"kind": "inline", "id": "b", "file": "new.py", "patch_set": 3, "message": "same text", "reviewer": None},
    ]

    assert _invoke(monkeypatch, config_path, "1", "--comments-all") == 0
    out, err = capsys.readouterr()
    assert not err
    for text in ("Published Gerrit comments", "Alice", "Bob", "Unknown author", "old.py:7", "new.py", message):
        assert text in out
    assert out.count("same text") == 2
    assert [path.read_bytes() for path in state_paths] == before


def test_comments_empty_discussion_is_success(monkeypatch, config_path, capsys, ssh_responses) -> None:
    ssh_responses({PROD: CHANGE})
    assert _invoke(monkeypatch, config_path, "1", "--comments", "--json") == 0
    assert json.loads(capsys.readouterr().out)[0]["gerrit_comments"] == []


def test_comments_and_clipboard_use_the_selected_row(monkeypatch, config_path, tmp_path, capsys, ssh_responses) -> None:
    calls = ssh_responses(
        {STAGING: {**CHANGE, "comments": [{"message": "Patch Set 1: From staging"}], "currentPatchSet": {"number": 1}}}
    )
    helper = tmp_path / "wl-copy"
    clipboard = tmp_path / "clipboard"
    helper.write_text('#!/bin/sh\n/bin/cat > "$TEST_CLIPBOARD"\n')
    helper.chmod(0o700)
    monkeypatch.setenv("WAYLAND_DISPLAY", "test-display")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("TEST_CLIPBOARD", str(clipboard))

    assert _invoke(monkeypatch, config_path, "2", "-s", "--comments", "--json") == 0
    (record,) = json.loads(capsys.readouterr().out)
    assert record["clipboard_copied"] is True
    assert record["gerrit_comments"][0]["message"] == "Patch Set 1: From staging"
    assert clipboard.read_bytes() == b"12345"
    assert calls == [(STAGING, True)]


def test_comments_preserve_long_lines_when_redirected(monkeypatch, config_path, capsys, ssh_responses) -> None:
    monkeypatch.setenv("COLUMNS", "40")
    url = "https://example.com/" + "long-path-segment/" * 8
    message = f"Follow this URL:\n{url}\nfor details."
    ssh_responses({PROD: {**CHANGE, "comments": [{"message": message}]}})

    assert _invoke(monkeypatch, config_path, "1", "--comments-all") == 0
    assert message in capsys.readouterr().out


def test_comments_link_keeps_balanced_parentheses(monkeypatch, config_path, capsys, ssh_responses) -> None:
    url = "https://example.com/wiki/Example_(disambiguation)"
    ssh_responses({PROD: {**CHANGE, "comments": [{"message": f"See ({url})."}]}})
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert _invoke(monkeypatch, config_path, "1", "--comments-all") == 0
    assert f";{url}\x1b\\" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("response", "diagnostic"),
    [
        ({"type": "error", "message": "query disabled"}, "query disabled"),
        ("connection failed", "connection failed"),
        ({**CHANGE, "comments": [{"timestamp": 1700000000}]}, "message"),
        (None, "not found"),
    ],
)
def test_comments_failure_preserves_details_and_reports_the_error(
    monkeypatch, config_path, capsys, ssh_responses, response, diagnostic
) -> None:
    ssh_responses({PROD: response})
    assert _invoke(monkeypatch, config_path, "1", "--comments", "--json") == 1
    out, err = capsys.readouterr()
    (record,) = json.loads(out)
    assert record["number"] == 12345
    assert "gerrit_comments" not in record
    assert diagnostic in record["gerrit_comments_error"].lower()
    assert diagnostic in err.lower()
