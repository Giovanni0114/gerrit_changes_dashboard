import json
from unittest.mock import MagicMock, patch

import pytest

from gcd.core import gerrit
from gcd.core.gerrit import GerritCommunication
from gcd.core.models import GerritInstance
from gcd.core.ssh import SshResult


def _instance() -> GerritInstance:
    return GerritInstance("prod", "gerrit.example.com", 22, "user@example.com")


@patch("gcd.core.gerrit.SSHCommunication")
def test_query_change_comments_returns_comment_records(ssh_communication: MagicMock) -> None:
    ssh_communication.return_value.execute_ssh_request.return_value = SshResult(
        True,
        duration=0.1,
        data='{"comments": [{"message": "looks good"}]}\n{"type": "stats"}',
    )

    result = GerritCommunication().query_change_comments(_instance(), "123")

    assert result == [{"message": "looks good"}]
    command = ssh_communication.return_value.execute_ssh_request.call_args.args[0]
    assert "123" in command
    assert "--comments" in command


@patch("gcd.core.gerrit.SSHCommunication")
def test_query_change_comments_returns_not_found_for_empty_query(ssh_communication: MagicMock) -> None:
    ssh_communication.return_value.execute_ssh_request.return_value = SshResult(True, duration=0.1, data="")

    result = GerritCommunication().query_change_comments(_instance(), "123")

    assert result == {"error": "Change not found"}


@patch("gcd.core.gerrit.SSHCommunication")
@pytest.mark.parametrize(
    "comments",
    [
        {"message": "not a list"},
        ["not a record"],
    ],
)
def test_query_change_comments_returns_error_for_malformed_comments(
    ssh_communication: MagicMock, comments: object
) -> None:
    ssh_communication.return_value.execute_ssh_request.return_value = SshResult(
        True,
        duration=0.1,
        data=json.dumps({"comments": comments}),
    )

    result = GerritCommunication().query_change_comments(_instance(), "123")

    assert result == {"error": "Could not get comments"}


@patch("gcd.core.gerrit.SSHCommunication")
@pytest.mark.parametrize(
    "data",
    [
        "not json",
        '"a scalar value"',
    ],
)
def test_query_change_comments_returns_error_for_invalid_query_record(ssh_communication: MagicMock, data: str) -> None:
    ssh_communication.return_value.execute_ssh_request.return_value = SshResult(True, duration=0.1, data=data)

    result = GerritCommunication().query_change_comments(_instance(), "123")

    assert result == {"error": "Could not get comments"}


@patch("gcd.core.gerrit.SSHCommunication")
def test_query_change_comments_returns_error_for_ssh_failure(ssh_communication: MagicMock) -> None:
    ssh_communication.return_value.execute_ssh_request.return_value = SshResult(
        False,
        duration=0.1,
        msg="connection failed",
    )

    result = GerritCommunication().query_change_comments(_instance(), "123")

    assert result == {"error": "Could not get comments"}


@pytest.mark.parametrize("include_comments", [False, True])
@patch("gcd.core.gerrit.SSHCommunication")
def test_lookup_change_by_number_uses_exact_query(ssh: MagicMock, include_comments: bool) -> None:
    ssh.return_value.execute_ssh_request.return_value = SshResult(
        True, 0.1, data='{"number":"123"}\n{"type":"stats","rowCount":1}'
    )

    assert GerritCommunication().lookup_change_by_number(_instance(), 123, include_comments=include_comments) == {
        "number": "123"
    }
    command = ssh.return_value.execute_ssh_request.call_args.args[0]
    assert "change:123" in command
    assert ("--comments" in command) == include_comments
    assert ("--patch-sets" in command) == include_comments
    assert "--current-patch-set" in command


@patch("gcd.core.gerrit.SSHCommunication")
def test_lookup_change_by_number_returns_none_on_no_match(ssh: MagicMock) -> None:
    ssh.return_value.execute_ssh_request.return_value = SshResult(True, 0.1, data='{"type":"stats","rowCount":0}')

    assert GerritCommunication().lookup_change_by_number(_instance(), 123) is None


@pytest.mark.parametrize(
    ("response", "diagnostic"),
    [
        (SshResult(False, 0.1, msg="connection failed"), "connection failed"),
        (SshResult(True, 0.1, data='{"type":"error","message":"query disabled"}'), "query disabled"),
        (SshResult(True, 0.1, data='{"number":123}\nnot json'), "Expecting value"),
        (SshResult(True, 0.1, data='{"number":124}\n{"type":"stats","rowCount":1}'), "124"),
        (SshResult(True, 0.1, data='{"number":123}\n{"number":123}\n{"type":"stats","rowCount":2}'), "multiple"),
        (OSError("ssh executable missing"), "ssh executable missing"),
    ],
)
@patch("gcd.core.gerrit.SSHCommunication")
def test_lookup_change_by_number_rejects_failed_queries(
    ssh: MagicMock, response: SshResult | OSError, diagnostic: str
) -> None:
    execute = ssh.return_value.execute_ssh_request
    if isinstance(response, OSError):
        execute.side_effect = response
    else:
        execute.return_value = response

    with pytest.raises(gerrit.GerritQueryError, match=diagnostic):
        GerritCommunication().lookup_change_by_number(_instance(), 123)


@pytest.mark.parametrize(
    "data",
    [
        "",
        '{"number":123}',
        '{"type":"stats","rowCount":1}',
        '{"number":123}\n{"type":"stats","rowCount":0}',
        '{"type":"stats","rowCount":1}\n{"number":123}',
        '{"number":123}\n{"type":"stats","rowCount":1,"moreChanges":true}',
    ],
)
@patch("gcd.core.gerrit.SSHCommunication")
def test_lookup_change_by_number_rejects_incomplete_response(ssh: MagicMock, data: str) -> None:
    ssh.return_value.execute_ssh_request.return_value = SshResult(True, 0.1, data=data)

    with pytest.raises(gerrit.GerritQueryError, match="incomplete"):
        GerritCommunication().lookup_change_by_number(_instance(), 123)


@patch("gcd.core.gerrit.SSHCommunication")
def test_lookup_change_by_number_preserves_unicode_in_json_rows(ssh: MagicMock) -> None:
    change = {"number": 123, "comments": [{"message": "before\u0085after"}]}
    wire = json.dumps(change, ensure_ascii=False) + '\n{"type":"stats","rowCount":1}'
    ssh.return_value.execute_ssh_request.return_value = SshResult(True, 0.1, data=wire)

    assert GerritCommunication().lookup_change_by_number(_instance(), 123, include_comments=True) == change
