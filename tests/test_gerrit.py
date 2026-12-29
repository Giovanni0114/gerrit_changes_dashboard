import json
import os
import shlex
import subprocess
from unittest.mock import MagicMock

import pytest

from gcd.core.gerrit import GerritCommunication, GerritQueryError, apply_gerrit_change
from gcd.core.models import GerritInstance, TrackedChange
from gcd.core.ssh import SshResult


def test_review_message_preserves_complete_message_as_one_ssh_argument():
    comm = GerritCommunication()
    comm.ssh_communication.execute_ssh_request = MagicMock(return_value=SshResult(True, duration=0.1, data=""))
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")
    message = 'Ready to merge; don\'t expand $HOME or "quotes" \\ paths --submit'

    result = comm.review_message(instance, "deadbeef", message)

    assert result == {"success": True}
    command = comm.ssh_communication.execute_ssh_request.call_args.args[0]
    assert command == [
        "ssh",
        "-x",
        "-p",
        "29418",
        "gerrit.example.com",
        "gerrit",
        "review",
        "deadbeef",
        "--message",
        shlex.quote(message),
    ]
    remote_command = " ".join(command[5:])
    result = subprocess.run(
        [
            "sh",
            "-c",
            'gerrit() { for argument do printf "<%s>" "$argument"; done; }; eval "$1"',
            "sh",
            remote_command,
        ],
        check=True,
        capture_output=True,
        env={**os.environ, "HOME": "/must-not-expand"},
        text=True,
    )

    assert result.stdout == f"<review><deadbeef><--message><{message}>"


def test_query_operators_passes_one_expression_after_separator():
    comm = GerritCommunication()
    comm.ssh_communication.execute_ssh_request = MagicMock(return_value=SshResult(True, duration=0.1, data=""))
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")

    result = comm.query_operators(instance, ["is:open", "hashtag:autobump_errors", "-age:1d"])

    assert result == []
    command = comm.ssh_communication.execute_ssh_request.call_args.args[0]
    assert command == [
        "ssh",
        "-x",
        "-p",
        "29418",
        "gerrit.example.com",
        "gerrit",
        "query",
        "--format=json",
        "--current-patch-set",
        "--",
        "'is:open hashtag:autobump_errors -age:1d'",
    ]
    remote_command = " ".join(command[5:])
    shell_result = subprocess.run(
        [
            "sh",
            "-c",
            'gerrit() { for argument do printf "<%s>" "$argument"; done; }; eval "$1"',
            "sh",
            remote_command,
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    assert shell_result.stdout == (
        "<query><--format=json><--current-patch-set><--><is:open hashtag:autobump_errors -age:1d>"
    )


@pytest.mark.parametrize(
    ("ssh_message", "expected"),
    [
        ("error: permission denied", {"error": "permission denied"}),
        ("connection closed", {"error": "Fatal: error occurred but no error message was collected"}),
    ],
)
def test_review_message_uses_review_error_contract(ssh_message, expected):
    comm = GerritCommunication()
    comm.ssh_communication.execute_ssh_request = MagicMock(return_value=SshResult(False, duration=0.1, msg=ssh_message))
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")

    assert comm.review_message(instance, "deadbeef", "Needs work") == expected


def test_query_changes_empty_returns_empty_without_ssh_call():
    comm = GerritCommunication()
    comm.ssh_communication.execute_ssh_request = MagicMock()
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")

    assert comm.query_changes(instance, []) == {}
    comm.ssh_communication.execute_ssh_request.assert_not_called()


def test_query_changes_rejects_invalid_chunk_size():
    comm = GerritCommunication()
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")

    with pytest.raises(ValueError, match="chunk_size"):
        comm.query_changes(instance, ["1"], chunk_size=0)


def test_query_changes_batches_deduplicates_and_marks_missing():
    comm = GerritCommunication()
    payload = "\n".join(
        [
            json.dumps({"number": "101", "subject": "first"}),
            json.dumps({"number": 103, "subject": "third"}),
            json.dumps({"number": 999, "subject": "unexpected"}),
            json.dumps({"type": "stats", "rowCount": 3}),
        ]
    )
    comm.ssh_communication.execute_ssh_request = MagicMock(return_value=SshResult(True, duration=0.1, data=payload))
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")

    results = comm.query_changes(instance, ["101", "102", "101", "103"])

    comm.ssh_communication.execute_ssh_request.assert_called_once()
    command = comm.ssh_communication.execute_ssh_request.call_args.args[0]
    assert command[-2:] == ["--", "'change:101 OR change:102 OR change:103'"]
    assert results == {
        "101": {"number": "101", "subject": "first"},
        "102": {"error": "Change not found"},
        "103": {"number": 103, "subject": "third"},
    }


def test_query_changes_chunks_requests():
    comm = GerritCommunication()
    responses = [
        SshResult(
            True,
            duration=0.1,
            data=json.dumps({"number": 1, "subject": "one"}) + "\n" + json.dumps({"number": 2, "subject": "two"}),
        ),
        SshResult(True, duration=0.1, data=json.dumps({"number": 3, "subject": "three"})),
    ]
    comm.ssh_communication.execute_ssh_request = MagicMock(side_effect=responses)
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")

    results = comm.query_changes(instance, ["1", "2", "3"], chunk_size=2)

    assert comm.ssh_communication.execute_ssh_request.call_count == 2
    first_cmd = comm.ssh_communication.execute_ssh_request.call_args_list[0].args[0]
    second_cmd = comm.ssh_communication.execute_ssh_request.call_args_list[1].args[0]
    assert first_cmd[-2:] == ["--", "'change:1 OR change:2'"]
    assert second_cmd[-2:] == ["--", "change:3"]
    assert results["1"]["subject"] == "one"
    assert results["2"]["subject"] == "two"
    assert results["3"]["subject"] == "three"


@pytest.mark.parametrize(
    ("ssh_result", "expected_error"),
    [
        (SshResult(False, duration=0.1, msg="connection failed"), "connection failed"),
        (
            SshResult(True, duration=0.1, data=json.dumps({"type": "error", "message": "invalid query"})),
            "invalid query",
        ),
    ],
)
def test_query_changes_propagates_chunk_errors(ssh_result, expected_error):
    comm = GerritCommunication()
    comm.ssh_communication.execute_ssh_request = MagicMock(return_value=ssh_result)
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")

    results = comm.query_changes(instance, ["1", "2"])

    assert results == {
        "1": {"error": expected_error},
        "2": {"error": expected_error},
    }


def test_submittable_query_checks_the_requested_change_and_returns_its_revision() -> None:
    comm = GerritCommunication()
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")
    payload = '{"number":42,"currentPatchSet":{"revision":"abc"}}\n{"type":"stats","rowCount":1}'
    execute = MagicMock(return_value=SshResult(True, duration=0.1, data=payload))
    comm.ssh_communication.execute_ssh_request = execute

    assert comm.lookup_submittable_revision(instance, 42) == "abc"
    command = execute.call_args.args[0]
    assert command[4] == "gerrit.example.com"
    assert "--current-patch-set" in command
    assert shlex.split(command[-1]) == ["change:42 is:submittable"]


def test_submittable_query_returns_none_for_an_empty_result() -> None:
    comm = GerritCommunication()
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")
    comm.ssh_communication.execute_ssh_request = MagicMock(
        return_value=SshResult(True, duration=0.1, data='{"type":"stats","rowCount":0}')
    )

    assert comm.lookup_submittable_revision(instance, 42) is None


@pytest.mark.parametrize(
    ("response", "error"),
    [
        ('{"number":43}\n{"type":"stats","rowCount":1}', "change number"),
        ('{"number":42}\n{"type":"stats","rowCount":1}', "current revision"),
        ('{"number":42,"currentPatchSet":{}}\n{"type":"stats","rowCount":1}', "current revision"),
        ('{"type":"stats","rowCount":1}', "incomplete"),
        ('{"type":"error","message":"invalid query"}', "invalid query"),
        ("not JSON", "Expecting value"),
        (None, "connection failed"),
    ],
)
def test_submittable_query_reports_failure(response: str | None, error: str) -> None:
    comm = GerritCommunication()
    instance = GerritInstance("prod", "gerrit.example.com", 29418, "tester@example.com")
    comm.ssh_communication.execute_ssh_request = MagicMock(
        return_value=SshResult(response is not None, duration=0.1, data=response, msg="connection failed")
    )

    with pytest.raises(GerritQueryError, match=error):
        comm.lookup_submittable_revision(instance, 42)


def test_apply_gerrit_change_marks_merged_status_as_submitted_without_subm_approval():
    ch = TrackedChange(number=42, instance="prod")

    apply_gerrit_change(ch, {"status": "MERGED", "currentPatchSet": {"approvals": []}})

    assert ch.submitted is True


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        (1700000000, 1700000000),
        ("1700000000", 1700000000),
        (None, None),
        ("", None),
        ("not-a-timestamp", None),
        (True, None),
        (False, None),
        ({}, None),
        ([], None),
    ],
)
def test_apply_gerrit_change_parses_last_updated(raw_value, expected):
    ch = TrackedChange(number=42, instance="prod", updated_at=123)

    apply_gerrit_change(ch, {"lastUpdated": raw_value})

    assert ch.updated_at == expected


def test_apply_gerrit_change_clears_updated_at_when_empty():
    ch = TrackedChange(number=42, instance="prod", updated_at=1700000000)

    apply_gerrit_change(ch, {})

    assert ch.updated_at is None
