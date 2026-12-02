import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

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


def _invoke(monkeypatch: pytest.MonkeyPatch, config_path: Path, *args: str) -> int:
    monkeypatch.setattr(sys, "argv", ["gcd", "--config", str(config_path), "board", *args])
    with pytest.raises(SystemExit) as exit_info:
        main()
    assert isinstance(exit_info.value.code, int)
    return exit_info.value.code


@pytest.mark.parametrize(("selector", "host"), [("staging:12345", STAGING), (":12345", PROD)])
def test_qualified_selector_contacts_only_selected_instance(
    monkeypatch, config_path, capsys, ssh_responses, selector, host
) -> None:
    calls = ssh_responses({PROD: CHANGE, STAGING: CHANGE})

    assert _invoke(monkeypatch, config_path, "comments", selector) == 0
    assert "No published comments." in capsys.readouterr().out
    assert calls == [(host, True)]


def test_bare_number_resolves_an_untracked_change(monkeypatch, config_path, capsys, ssh_responses) -> None:
    calls = ssh_responses({PROD: None, STAGING: CHANGE})

    assert _invoke(monkeypatch, config_path, "comments", "12345", "--json") == 0
    assert json.loads(capsys.readouterr().out)["instance"] == "staging"
    assert set(calls[:-1]) == {(PROD, False), (STAGING, False)}
    assert calls[-1] == (STAGING, True)


def test_bare_number_rejects_duplicate_even_if_only_one_is_tracked(
    monkeypatch, config_path, capsys, ssh_responses
) -> None:
    config_path.with_name("changes.json").write_text('[{"number":12345,"instance":"prod"}]')
    calls = ssh_responses({PROD: CHANGE, STAGING: CHANGE})

    assert _invoke(monkeypatch, config_path, "comments", "12345", "--json") == 1
    out, err = capsys.readouterr()
    assert not out
    assert "prod:12345" in err and "staging:12345" in err
    assert set(calls) == {(PROD, False), (STAGING, False)}


@pytest.mark.parametrize(
    ("responses", "diagnostic"),
    [
        ({PROD: None, STAGING: None}, "not found"),
        ({PROD: CHANGE, STAGING: "connection failed"}, "could not verify"),
        ({PROD: None, STAGING: "connection failed"}, "could not verify"),
    ],
)
def test_bare_number_reports_unresolved_lookup(
    monkeypatch, config_path, capsys, ssh_responses, responses, diagnostic
) -> None:
    calls = ssh_responses(responses)

    assert _invoke(monkeypatch, config_path, "comments", "12345") == 1
    out, err = capsys.readouterr()
    assert not out
    assert diagnostic in err.lower()
    assert set(calls) == {(PROD, False), (STAGING, False)}


@pytest.mark.parametrize(
    "args",
    [
        ("comments", "0"),
        ("comments", "work:"),
        ("comments", "work:1:2"),
        ("comments", "work:+1"),
        ("--reload", "comments", ":12345"),
        ("comments", ":12345", "--reload"),
        ("--json", "comments", ":12345"),
    ],
)
def test_comments_rejects_invalid_cli_syntax(monkeypatch, config_path, ssh_responses, args) -> None:
    calls = ssh_responses({})

    assert _invoke(monkeypatch, config_path, *args) == 2
    assert not calls


@pytest.mark.parametrize(
    ("selector", "config_state", "diagnostic"),
    [
        ("work:12345", "existing", "work"),
        (":12345", "no instances", "No Gerrit instances configured"),
        (":12345", "missing", "Config file not found"),
    ],
)
def test_comments_reports_config_errors_on_stderr(
    monkeypatch, config_path, capsys, ssh_responses, selector, config_state, diagnostic
) -> None:
    if config_state == "missing":
        config_path = config_path.with_name("missing.toml")
    elif config_state == "no instances":
        config_path.write_text("[config]\n")
    calls = ssh_responses({})

    assert _invoke(monkeypatch, config_path, "comments", selector, "--json") == 1
    out, err = capsys.readouterr()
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

    assert _invoke(monkeypatch, config_path, "comments", ":12345", "--json") == 0
    out, err = capsys.readouterr()
    assert not err
    assert json.loads(out) == {
        "instance": "prod",
        "number": 12345,
        "comments": [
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
        ],
    }

    assert _invoke(monkeypatch, config_path, "comments", ":12345") == 0
    out, err = capsys.readouterr()
    assert not err
    for text in ("prod:12345", "Alice", "Bob", "Unknown author", "old.py:7", "new.py", message):
        assert text in out
    assert out.count("same text") == 2
    assert [path.read_bytes() for path in state_paths] == before


def test_comments_empty_discussion_is_success(monkeypatch, config_path, capsys, ssh_responses) -> None:
    ssh_responses({PROD: CHANGE})
    assert _invoke(monkeypatch, config_path, "comments", ":12345", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"instance": "prod", "number": 12345, "comments": []}


def test_comments_preserve_long_lines_when_redirected(monkeypatch, config_path, capsys, ssh_responses) -> None:
    monkeypatch.setenv("COLUMNS", "40")
    url = "https://example.com/" + "long-path-segment/" * 8
    message = f"Follow this URL:\n{url}\nfor details."
    ssh_responses({PROD: {**CHANGE, "comments": [{"message": message}]}})

    assert _invoke(monkeypatch, config_path, "comments", ":12345") == 0
    assert message in capsys.readouterr().out


@pytest.mark.parametrize(
    ("response", "diagnostic"),
    [
        ({"type": "error", "message": "query disabled"}, "query disabled"),
        ("connection failed", "connection failed"),
        ({**CHANGE, "comments": [{"timestamp": 1700000000}]}, "message"),
        (None, "not found"),
    ],
)
def test_comments_failure_produces_no_result(
    monkeypatch, config_path, capsys, ssh_responses, response, diagnostic
) -> None:
    ssh_responses({PROD: response})
    assert _invoke(monkeypatch, config_path, "comments", ":12345", "--json") == 1
    out, err = capsys.readouterr()
    assert not out
    assert diagnostic in err.lower()
