from __future__ import annotations

import argparse
import json
import sys
from io import StringIO
from pathlib import Path
from threading import Event

import pytest
from rich.console import Console

from gcd.cli import board
from gcd.cli.board import run
from gcd.cli.query import render_table
from gcd.core.cache import SshCache
from gcd.core.ci_jobs import CiJobCounts
from gcd.core.config import AppConfig
from gcd.core.live_board import LiveBoard
from gcd.core.models import ApprovalEntry, TrackedChange
from gcd.core.ssh import SSHCommunication, SshResult
from gcd.tui import app as app_module

pytestmark = pytest.mark.usefixtures("live_runtime")


class FailIfCalledGerrit:
    def query_change(self, instance, change_id):
        raise AssertionError("plain board must not query Gerrit")

    def query_changes(self, instance, change_ids):
        raise AssertionError("plain board must not query Gerrit")


class FakeBoardGerrit:
    def __init__(self, responses: dict[tuple[str, str], dict]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str]] = []
        self.batch_calls: list[tuple[str, list[str]]] = []

    def query_change(self, instance, change_id):
        key = (instance.name, change_id)
        self.calls.append(key)
        return dict(self.responses[key])

    def query_changes(self, instance, change_ids):
        ids = [str(cid) for cid in change_ids]
        self.batch_calls.append((instance.name, ids))
        for cid in ids:
            self.calls.append((instance.name, cid))
        return {cid: dict(self.responses[(instance.name, cid)]) for cid in ids}


class OutOfOrderGerrit(FakeBoardGerrit):
    def __init__(self, responses: dict[tuple[str, str], dict]) -> None:
        super().__init__(responses)
        self.second_completed = Event()

    def query_changes(self, instance, change_ids):
        ids = [str(cid) for cid in change_ids]
        self.batch_calls.append((instance.name, ids))
        for cid in ids:
            self.calls.append((instance.name, cid))
        if "1" in ids:
            assert self.second_completed.wait(timeout=2)
        else:
            self.second_completed.set()
        return {cid: dict(self.responses[(instance.name, cid)]) for cid in ids}


class ExternalCacheUpdateGerrit(FakeBoardGerrit):
    def __init__(self, config, responses: dict[tuple[str, str], dict]) -> None:
        super().__init__(responses)
        self.config = config

    def query_changes(self, instance, change_ids):
        external = SshCache(self.config.cache_path)
        external.cache(TrackedChange(number=99, instance="prod", subject="external update"))
        external.save_file()
        return super().query_changes(instance, change_ids)


def _args(*, json_output: bool = False, reload: bool = False) -> argparse.Namespace:
    return argparse.Namespace(json=json_output, reload=reload)


def _track(config, *entries: dict) -> None:
    config.changes_path.write_text(json.dumps(list(entries)) + "\n")


def _cache(config, *changes: TrackedChange) -> None:
    cache = SshCache(config.cache_path)
    for change in changes:
        cache.cache(change)
    cache.save_file()


def _console() -> tuple[Console, StringIO]:
    stream = StringIO()
    return Console(file=stream, force_terminal=False, width=120), stream


def _gerrit_change(number: int, subject: str, owner: str = "Jane Doe") -> dict:
    return {
        "number": str(number),
        "project": "team/project",
        "subject": subject,
        "owner": {"name": owner},
        "url": f"https://gerrit.example.com/c/{number}",
        "status": "NEW",
        "wip": False,
        "currentPatchSet": {
            "number": "4",
            "revision": f"revision-{number}",
            "approvals": [{"type": "Code-Review", "value": "2", "by": {"name": "Reviewer"}}],
        },
        "rawOnly": "must not leak",
    }


def test_plain_board_reads_cache_without_querying(config):
    _track(config, {"number": 101, "instance": "prod"})
    _cache(
        config,
        TrackedChange(
            number=101,
            instance="prod",
            subject="Cached subject",
            project="team/project",
            owner={"name": "Jane Doe"},
            url="https://gerrit.example.com/c/101",
        ),
    )
    console, output = _console()

    status = run(config, _args(), comm=FailIfCalledGerrit(), console=console)

    assert status == 0
    assert "Cached subject" in output.getvalue()
    assert "Jane Doe" in output.getvalue()


def test_plain_board_includes_all_local_states(config):
    entries = [
        {"number": 1, "instance": "prod"},
        {"number": 2, "instance": "prod", "waiting": True},
        {"number": 3, "instance": "prod", "disabled": True},
        {"number": 4, "instance": "prod", "deleted": True},
    ]
    _track(config, *entries)
    _cache(
        config,
        *(TrackedChange(number=n, instance="prod", subject=f"subject {n}") for n in range(1, 5)),
    )
    console, output = _console()

    status = run(config, _args(), comm=FailIfCalledGerrit(), console=console)

    assert status == 0
    assert all(f"subject {n}" in output.getvalue() for n in range(1, 5))


def test_plain_board_missing_cache_is_visible_and_fails(config, capsys):
    _track(config, {"number": 101, "instance": "prod"})
    console, output = _console()

    status = run(config, _args(), comm=FailIfCalledGerrit(), console=console)

    assert status == 1
    assert "101" in output.getvalue()
    assert "no cached data; run board --reload" in capsys.readouterr().err


def test_query_renderer_keeps_missing_fields_blank():
    console, output = _console()

    render_table(console, "prod", [{"number": 101}])

    assert output.getvalue().count("?") == 1  # Existing Owner fallback only.


def test_plain_board_does_not_rewrite_cache(config):
    _track(config, {"number": 101, "instance": "prod"})
    _cache(config, TrackedChange(number=101, instance="prod", subject="cached"))
    before = config.cache_path.read_bytes()
    console, _ = _console()

    run(config, _args(), comm=FailIfCalledGerrit(), console=console)

    assert config.cache_path.read_bytes() == before


def test_empty_board_shows_empty_state(config):
    console, output = _console()

    status = run(config, _args(), comm=FailIfCalledGerrit(), console=console)

    assert status == 0
    assert "No tracked changes" in output.getvalue()


def test_empty_board_json_is_empty_array(config, capsys):
    status = run(config, _args(json_output=True), comm=FailIfCalledGerrit())

    assert status == 0
    assert json.loads(capsys.readouterr().out) == []


def test_table_keeps_tracking_order_when_tui_is_unavailable(config, live_runtime):
    _track(
        config,
        {"number": 1, "instance": "staging"},
        {"number": 2, "instance": "prod"},
        {"number": 3, "instance": "staging"},
    )
    _cache(
        config,
        TrackedChange(number=1, instance="staging", subject="first"),
        TrackedChange(number=2, instance="prod", subject="second"),
        TrackedChange(number=3, instance="staging", subject="third"),
    )
    console, output = _console()

    assert run(config, _args(), console=console) == 0

    text = output.getvalue()
    assert "Index" in text and "Instance" in text
    rows = [line.split("│")[1].strip() for line in text.splitlines() if line.startswith("│")]
    assert rows == ["—", "—", "—"]
    assert text.index("first") < text.index("second") < text.index("third")


def test_board_sorts_by_live_tui_index_across_instances_then_unassigned(config, live_runtime, capsys):
    changes = [
        TrackedChange(10, "prod", subject="Hidden"),
        TrackedChange(42, "prod", subject="Second assigned"),
        TrackedChange(42, "staging", subject="First assigned"),
        TrackedChange(17, "staging", subject="Third assigned"),
        TrackedChange(18, "prod", subject="Newly tracked"),
    ]
    _track(config, *({"instance": change.instance, "number": change.number} for change in changes))
    _cache(config, *changes)
    console, output = _console()

    with LiveBoard(config.changes_path) as owner:
        owner.publish(
            tuple(
                json.dumps({"instance": change.instance, "number": change.number}).encode()
                for change in (changes[2], changes[1], changes[2], changes[3])
            )
        )
        assert run(config, _args(), comm=FailIfCalledGerrit(), console=console) == 0
        assert run(config, _args(json_output=True), comm=FailIfCalledGerrit()) == 0

    records = json.loads(capsys.readouterr().out)
    assert [(row["indices"], row["instance"], row["number"]) for row in records] == [
        ([1, 3], "staging", 42),
        ([2], "prod", 42),
        ([4], "staging", 17),
        ([], "prod", 10),
        ([], "prod", 18),
    ]

    rows = [line.split("│")[1:-1] for line in output.getvalue().splitlines() if line.startswith("│")]
    assert [tuple(cell.strip() for cell in row[:3]) for row in rows] == [
        ("1, 3", "staging", "42"),
        ("2", "prod", "42"),
        ("4", "staging", "17"),
        ("—", "prod", "10"),
        ("—", "prod", "18"),
    ]


def test_board_keeps_a_displayed_row_until_the_tui_repaints(config, capsys):
    with LiveBoard(config.changes_path) as owner:
        owner.publish((b'{"number":42,"instance":"staging","subject":"Still displayed"}',))
        assert run(config, _args(json_output=True), comm=FailIfCalledGerrit()) == 0

    (record,) = json.loads(capsys.readouterr().out)
    assert (record["indices"], record["number"], record["subject"]) == ([1], 42, "Still displayed")


@pytest.mark.parametrize("reload", [False, True], ids=["cached", "reload"])
def test_board_skips_live_rows_from_a_different_endpoint(
    config: AppConfig, capsys: pytest.CaptureFixture[str], reload: bool
) -> None:
    tui_path = config.path.with_name("tui.toml")
    tui_path.write_text(
        config.path.read_text()
        .replace("./cache.json", "./tui-cache.json")
        .replace("gerrit.example.com", "other-gerrit.example.com")
        .replace("[instance.prod]", '[instance.prod]\nci_mongodb_uri = "mongodb://other-ci.example.com"')
        .replace("[instance.staging]", '[instance.staging]\nci_mongodb_uri = "mongodb://staging-ci.example.com"')
    )
    tui_config = AppConfig(tui_path)
    cli_entries = ({"instance": "prod", "number": 42}, {"instance": "staging", "number": 43})
    _track(config, *cli_entries, {"instance": "prod", "number": 44}, {"instance": "staging", "number": 45})
    _cache(
        tui_config,
        TrackedChange(42, "prod", subject="Other server's change", current_patchset_number=4),
        TrackedChange(43, "staging", subject="Displayed staging change", current_patchset_number=4),
        TrackedChange(44, "prod", subject="Other server's live-only change"),
        TrackedChange(45, "staging", subject="Matching live-only change"),
    )
    _cache(
        config,
        TrackedChange(42, "prod", subject="CLI cached prod", current_patchset_number=4),
        TrackedChange(43, "staging", subject="CLI cached staging", current_patchset_number=4),
    )

    comm = (
        FakeBoardGerrit(
            {
                ("prod", "42"): _gerrit_change(42, "CLI refreshed prod"),
                ("staging", "43"): _gerrit_change(43, "CLI refreshed staging"),
            }
        )
        if reload
        else FailIfCalledGerrit()
    )
    with LiveBoard(tui_config.changes_path) as owner:
        tui = app_module.App(tui_config, live_board=owner)
        prod, staging = tui_config.instances
        tui._ci_counts = {
            (prod, 42, 4): CiJobCounts(passed=0, running=9, failed=0, job_names={"running": ["Other server's CI"]}),
            (staging, 43, 4): CiJobCounts(passed=1, running=2, failed=0),
        }
        tui.build()
        owner.publish(tui._pending_live_rows)
        _track(config, *cli_entries)  # The TUI has not yet repainted after the removals.

        assert run(config, _args(json_output=True, reload=reload), comm=comm) == 0

    records = json.loads(capsys.readouterr().out)
    assert [
        (row["instance"], row["number"], row["indices"], row["subject"], row["ci_running_jobs"]) for row in records
    ] == [
        ("staging", 43, [2], "CLI refreshed staging" if reload else "CLI cached staging", None if reload else 2),
        ("staging", 45, [4], "Matching live-only change", None),
        ("prod", 42, [], "CLI refreshed prod" if reload else "CLI cached prod", None),
    ]
    assert "ci_job_names" not in records[-1]


@pytest.mark.parametrize("reload", [False, True], ids=["cached", "reload"])
def test_board_skips_live_rows_with_null_endpoints(
    config: AppConfig, capsys: pytest.CaptureFixture[str], reload: bool
) -> None:
    _track(config, {"instance": "prod", "number": 42}, {"instance": "prod", "number": 43})
    _cache(config, *(TrackedChange(number, "prod", current_patchset_number=4) for number in (42, 43)))
    comm = (
        FakeBoardGerrit({("prod", str(number)): _gerrit_change(number, "Refreshed") for number in (42, 43)})
        if reload
        else FailIfCalledGerrit()
    )

    with LiveBoard(config.changes_path) as owner:
        owner.publish(
            (
                b'{"instance":"prod","number":42,"ssh_endpoint":null,"current_patchset_number":4,"ci_running_jobs":9}',
                b'{"instance":"retired","number":44,"ssh_endpoint":null,"ci_running_jobs":null}',
                b'{"instance":"prod","number":43,"ssh_endpoint":["gerrit.example.com","22"]}',
            )
        )
        assert run(config, _args(json_output=True, reload=reload), comm=comm) == 0

    records = json.loads(capsys.readouterr().out)
    assert [(row["number"], row["indices"], row["ci_running_jobs"]) for row in records] == [
        (43, [3], None),
        (42, [], None),
    ]


def test_reload_ignores_stale_tui_error_on_live_only_row(config: AppConfig, capsys: pytest.CaptureFixture[str]) -> None:
    current_change = {"instance": "prod", "number": 43}
    _track(config, {"instance": "prod", "number": 42}, current_change)
    comm = FakeBoardGerrit({("prod", "43"): _gerrit_change(43, "Refreshed")})

    with LiveBoard(config.changes_path) as owner:
        owner.publish(
            (
                b'{"instance":"prod","number":42,"ssh_endpoint":["gerrit.example.com","22"],'
                b'"subject":"Still displayed","error":"Previous TUI refresh failed"}',
                b'{"instance":"prod","number":43,"ssh_endpoint":["gerrit.example.com","22"]}',
            )
        )
        _track(config, current_change)  # Row 1 was removed but is still painted.

        status = run(config, _args(json_output=True, reload=True), comm=comm)
        out, err = capsys.readouterr()
        assert status == 0, out
        assert not err
        records = json.loads(out)
        assert [(row["number"], row["indices"], row["subject"]) for row in records] == [
            (42, [1], "Still displayed"),
            (43, [2], "Refreshed"),
        ]
        assert all("error" not in row for row in records)

        assert run(config, argparse.Namespace(row_index=1, json=True)) == 0
        (row,) = json.loads(capsys.readouterr().out)
        assert row["error"] == "Previous TUI refresh failed"


def test_cached_json_uses_normalized_schema(config, capsys):
    _track(config, {"number": 101, "instance": "prod", "comments": ["Follow up\nwith reviewer", "#release"]})
    _cache(
        config,
        TrackedChange(
            number=101,
            instance="prod",
            subject="cached",
            project="team/project",
            owner={"name": "Jane Doe"},
            approvals=[ApprovalEntry("Code-Review", "2", "Reviewer")],
        ),
    )

    assert run(config, _args(json_output=True), comm=FailIfCalledGerrit()) == 0

    records = json.loads(capsys.readouterr().out)
    assert set(records[0]) == {
        "number",
        "instance",
        "indices",
        "project",
        "subject",
        "owner",
        "url",
        "current_revision",
        "current_patchset_number",
        "updated_at",
        "submitted",
        "abandoned",
        "is_wip",
        "waiting",
        "disabled",
        "deleted",
        "comments",
        "approvals",
        "ci_running_jobs",
        "ci_passed_jobs",
        "ci_failed_jobs",
    }
    assert records[0]["updated_at"] is None
    assert records[0]["ci_running_jobs"] is None
    assert records[0]["comments"] == ["Follow up\nwith reviewer", "#release"]
    assert records[0]["approvals"] == [{"label": "Code-Review", "value": "2", "by": "Reviewer"}]


def test_missing_cache_json_contains_identity_and_error(config, capsys):
    _track(config, {"number": 101, "instance": "prod", "comments": ["Review after CI"]})

    assert run(config, _args(json_output=True), comm=FailIfCalledGerrit()) == 1

    record = json.loads(capsys.readouterr().out)[0]
    assert record["number"] == 101
    assert record["instance"] == "prod"
    assert record["comments"] == ["Review after CI"]
    assert record["approvals"] == []
    assert record["error"] == "no cached data; run board --reload"


def test_board_uses_live_ci_counts_only_for_matching_patchsets(config, capsys):
    _track(config, {"number": 10, "instance": "prod"}, {"number": 11, "instance": "prod"})
    _cache(config, *(TrackedChange(number, "prod", current_patchset_number=3) for number in (10, 11)))
    with LiveBoard(config.changes_path) as owner:
        owner.publish(
            (
                b'{"instance":"prod","number":10,"current_patchset_number":3,'
                b'"ci_passed_jobs":2,"ci_running_jobs":0,"ci_failed_jobs":1}',
                b'{"instance":"prod","number":11,"current_patchset_number":2,"ci_running_jobs":4,"ci_failed_jobs":2}',
            )
        )
        assert run(config, _args(json_output=True), comm=FailIfCalledGerrit()) == 0
        records = json.loads(capsys.readouterr().out)
        assert [record["ci_running_jobs"] for record in records] == [0, None]
        assert [record.get("ci_passed_jobs") for record in records] == [2, None]
        assert [record["ci_failed_jobs"] for record in records] == [1, None]

        console, output = _console()
        assert run(config, _args(), comm=FailIfCalledGerrit(), console=console) == 0
        assert "CI" in output.getvalue()
        rows = [line.split("│")[1:-1] for line in output.getvalue().splitlines() if line.startswith("│")]
        assert [row[-1].strip() for row in rows] == ["2/0/1", ""]


def test_reload_queries_ci_for_the_refreshed_patchset(config_path, monkeypatch, capsys):
    config_path.write_text(
        config_path.read_text().replace(
            "[instance.prod]", '[instance.prod]\nci_mongodb_uri = "mongodb://reports.example.com"'
        )
    )
    config = AppConfig(config_path)
    _track(config, {"number": 10, "instance": "prod"})
    _cache(config, TrackedChange(10, "prod", current_patchset_number=2))
    comm = FakeBoardGerrit({("prod", "10"): _gerrit_change(10, "Updated")})

    def counts(instance, patchsets):
        assert instance.name == "prod"
        assert patchsets == {10: 4}
        return {10: CiJobCounts(passed=5, running=8, failed=3)}

    monkeypatch.setattr(board, "ci_job_counts", counts, raising=False)
    assert run(config, _args(json_output=True, reload=True), comm=comm) == 0
    record = json.loads(capsys.readouterr().out)[0]
    assert (record["ci_passed_jobs"], record["ci_running_jobs"], record["ci_failed_jobs"]) == (5, 8, 3)


def test_plain_board_does_not_construct_gerrit(config, monkeypatch):
    _track(config, {"number": 101, "instance": "prod"})
    _cache(config, TrackedChange(number=101, instance="prod", subject="cached"))
    console, _ = _console()

    def fail_constructor():
        raise AssertionError("plain board must not construct GerritCommunication")

    monkeypatch.setattr("gcd.cli.board.GerritCommunication", fail_constructor)

    assert run(config, _args(), console=console) == 0


def test_reload_queries_every_state_and_persists_successes(config):
    entries = [
        {"number": 1, "instance": "prod"},
        {"number": 2, "instance": "prod", "waiting": True},
        {"number": 3, "instance": "prod", "disabled": True},
        {"number": 4, "instance": "prod", "deleted": True},
    ]
    _track(config, *entries)
    comm = FakeBoardGerrit({("prod", str(n)): _gerrit_change(n, f"fresh {n}") for n in range(1, 5)})
    console, _ = _console()

    assert run(config, _args(reload=True), comm=comm, console=console) == 0

    assert set(comm.calls) == {("prod", str(n)) for n in range(1, 5)}
    assert comm.batch_calls == [("prod", ["1", "2", "3", "4"])]
    cached = SshCache(config.cache_path)
    target = TrackedChange(number=1, instance="prod")
    cached.hydrate(target)
    assert target.subject == "fresh 1"
    assert target.owner == {"name": "Jane Doe"}


def test_reload_keeps_change_metadata_when_patchset_number_is_invalid(config, capsys):
    _track(config, {"number": 10, "instance": "prod"})
    change = _gerrit_change(10, "Updated")
    change["currentPatchSet"]["number"] = "unknown"
    change["currentPatchSet"]["approvals"][0]["by"] = None
    comm = FakeBoardGerrit({("prod", "10"): change})

    assert run(config, _args(json_output=True, reload=True), comm=comm) == 0
    (record,) = json.loads(capsys.readouterr().out)
    assert record["subject"] == "Updated"
    assert record["current_patchset_number"] is None
    assert record["approvals"] == [{"label": "Code-Review", "value": "2", "by": ""}]


def test_reload_unknown_instance_does_not_query_it(config, capsys):
    _track(
        config,
        {"number": 1, "instance": "retired"},
        {"number": 2, "instance": "prod"},
    )
    comm = FakeBoardGerrit({("prod", "2"): _gerrit_change(2, "fresh")})
    console, _ = _console()

    assert run(config, _args(reload=True), comm=comm, console=console) == 1

    assert comm.calls == [("prod", "2")]
    assert 'unknown instance "retired"' in capsys.readouterr().err


def test_failed_reload_keeps_stale_cache_and_saves_other_successes(config, capsys):
    _track(
        config,
        {"number": 1, "instance": "prod"},
        {"number": 2, "instance": "prod"},
    )
    _cache(
        config,
        TrackedChange(number=1, instance="prod", subject="stale one"),
        TrackedChange(number=2, instance="prod", subject="stale two"),
    )
    comm = FakeBoardGerrit(
        {
            ("prod", "1"): {"error": "connection failed"},
            ("prod", "2"): _gerrit_change(2, "fresh two"),
        }
    )
    console, output = _console()

    assert run(config, _args(reload=True), comm=comm, console=console) == 1

    text = output.getvalue()
    assert "stale one" in text
    assert "fresh two" in text
    assert "connection failed" in capsys.readouterr().err
    cache = SshCache(config.cache_path)
    first = TrackedChange(number=1, instance="prod")
    second = TrackedChange(number=2, instance="prod")
    cache.hydrate(first)
    cache.hydrate(second)
    assert first.subject == "stale one"
    assert second.subject == "fresh two"


def test_reload_exception_keeps_stale_cache_and_continues(config, capsys):
    _track(
        config,
        {"number": 1, "instance": "staging"},
        {"number": 2, "instance": "prod"},
    )
    _cache(
        config,
        TrackedChange(number=1, instance="staging", subject="stale one"),
        TrackedChange(number=2, instance="prod", subject="stale two"),
    )

    class RaisingGerrit(FakeBoardGerrit):
        def query_changes(self, instance, change_ids):
            if instance.name == "staging":
                raise OSError("transport broke")
            return super().query_changes(instance, change_ids)

    comm = RaisingGerrit({("prod", "2"): _gerrit_change(2, "fresh two")})
    console, output = _console()

    assert run(config, _args(reload=True), comm=comm, console=console) == 1

    assert "stale one" in output.getvalue()
    assert "fresh two" in output.getvalue()
    assert "transport broke" in capsys.readouterr().err


def test_reload_preserves_external_cache_updates(config):
    _track(config, {"number": 1, "instance": "prod"})
    comm = ExternalCacheUpdateGerrit(config, {("prod", "1"): _gerrit_change(1, "fresh one")})
    console, _ = _console()

    assert run(config, _args(reload=True), comm=comm, console=console) == 0

    cache = SshCache(config.cache_path)
    external = TrackedChange(number=99, instance="prod")
    refreshed = TrackedChange(number=1, instance="prod")
    cache.hydrate(external)
    cache.hydrate(refreshed)
    assert external.subject == "external update"
    assert refreshed.subject == "fresh one"


def test_reload_saves_cache_once(config, monkeypatch):
    _track(
        config,
        {"number": 1, "instance": "prod"},
        {"number": 2, "instance": "prod"},
    )
    comm = FakeBoardGerrit(
        {
            ("prod", "1"): _gerrit_change(1, "fresh one"),
            ("prod", "2"): _gerrit_change(2, "fresh two"),
        }
    )
    save_count = 0
    original_save = SshCache.save_file

    def counted_save(cache):
        nonlocal save_count
        save_count += 1
        return original_save(cache)

    monkeypatch.setattr(SshCache, "save_file", counted_save)
    console, _ = _console()

    assert run(config, _args(reload=True), comm=comm, console=console) == 0
    assert save_count == 1


def test_reload_batches_queries_per_instance_and_preserves_order(config, capsys):
    _track(
        config,
        {"number": 1, "instance": "staging"},
        {"number": 2, "instance": "prod"},
        {"number": 3, "instance": "staging"},
        {"number": 4, "instance": "prod"},
    )
    comm = FakeBoardGerrit(
        {
            ("staging", "1"): _gerrit_change(1, "s1"),
            ("prod", "2"): _gerrit_change(2, "p2"),
            ("staging", "3"): _gerrit_change(3, "s3"),
            ("prod", "4"): _gerrit_change(4, "p4"),
        }
    )

    assert run(config, _args(json_output=True, reload=True), comm=comm) == 0

    records = json.loads(capsys.readouterr().out)
    assert [(r["instance"], r["number"], r["subject"]) for r in records] == [
        ("staging", 1, "s1"),
        ("prod", 2, "p2"),
        ("staging", 3, "s3"),
        ("prod", 4, "p4"),
    ]
    assert sorted(comm.batch_calls) == [("prod", ["2", "4"]), ("staging", ["1", "3"])]


def test_reload_json_uses_normalized_schema_and_file_order(config, capsys):
    _track(
        config,
        {"number": 1, "instance": "staging", "comments": ["Ready for review"]},
        {"number": 2, "instance": "prod"},
    )
    _cache(config, TrackedChange(number=1, instance="staging", approvals=[ApprovalEntry("Verified", "-1", "CI")]))
    comm = OutOfOrderGerrit(
        {
            ("staging", "1"): _gerrit_change(1, "first"),
            ("prod", "2"): _gerrit_change(2, "second"),
        }
    )

    assert run(config, _args(json_output=True, reload=True), comm=comm) == 0

    records = json.loads(capsys.readouterr().out)
    assert [record["number"] for record in records] == [1, 2]
    assert all("rawOnly" not in record for record in records)
    assert records[0]["current_patchset_number"] == 4
    assert records[0]["comments"] == ["Ready for review"]
    assert records[0]["approvals"] == [{"label": "Code-Review", "value": "2", "by": "Reviewer"}]
    assert records[1]["comments"] == []


@pytest.mark.parametrize(
    ("extra_args", "expected"),
    [
        ([], (False, False)),
        (["--json"], (True, False)),
        (["--reload"], (False, True)),
        (["--json", "--reload"], (True, True)),
    ],
)
def test_main_dispatches_board_flags(config_path, monkeypatch, extra_args, expected):
    received = []

    def fake_board_run(config, args):
        received.append((args.json, args.reload))
        return 7

    monkeypatch.setattr("gcd.cli.board.run", fake_board_run)
    monkeypatch.setattr(sys, "argv", ["gcd", "--config", str(config_path), "board", *extra_args])

    with pytest.raises(SystemExit) as exit_info:
        app_module.main()

    assert exit_info.value.code == 7
    assert received == [expected]


@pytest.fixture
def add_to_board(config_path, monkeypatch):
    def invoke(*selectors, responses):
        def execute(_self, command):
            host = command[4]
            number = int(command[-1].removeprefix("change:"))
            response = responses[(host, number)]
            if isinstance(response, str):
                return SshResult(False, 0.1, msg=response)
            rows = [_gerrit_change(number, "Example change")] if response else []
            rows.append({"type": "stats", "rowCount": len(rows)})
            return SshResult(True, 0.1, data="\n".join(json.dumps(row) for row in rows))

        monkeypatch.setattr(SSHCommunication, "execute_ssh_request", execute)
        monkeypatch.setattr(sys, "argv", ["gcd", "--config", str(config_path), "add", *selectors])
        with pytest.raises(SystemExit) as exit_info:
            app_module.main()
        return exit_info.value.code

    return invoke


def test_add_saves_changes_for_an_open_tui(app, config, add_to_board, capsys):
    status = add_to_board(
        "staging:101",
        ":101",
        "102",
        "--json",
        responses={
            ("gerrit-staging.example.com", 101): True,
            ("gerrit.example.com", 101): True,
            ("gerrit.example.com", 102): False,
            ("gerrit-staging.example.com", 102): True,
        },
    )

    assert status == 0
    assert json.loads(capsys.readouterr().out) == [
        {"instance": "staging", "number": 101, "status": "added", "url": "https://gerrit.example.com/c/101"},
        {"instance": "prod", "number": 101, "status": "added", "url": "https://gerrit.example.com/c/101"},
        {"instance": "staging", "number": 102, "status": "added", "url": "https://gerrit.example.com/c/102"},
    ]
    assert app.reload_config()
    assert [(ch.instance, ch.number) for ch in app.changes.get_all()] == [
        ("staging", 101),
        ("prod", 101),
        ("staging", 102),
    ]
    assert json.loads(config.cache_path.read_text()) == {}


def test_board_add_preserves_existing_entries_and_skips_repeats(config, add_to_board, capsys):
    existing = {"number": 101, "instance": "prod", "deleted": True, "comments": ["Keep this note"]}
    _track(config, existing)

    assert (
        add_to_board(
            ":101",
            "prod:102",
            ":102",
            responses={("gerrit.example.com", 101): True, ("gerrit.example.com", 102): True},
        )
        == 0
    )

    assert json.loads(config.changes_path.read_text()) == [existing, {"number": 102, "instance": "prod"}]
    out = capsys.readouterr().out
    assert "Already tracked" in out and "prod" in out and "101" in out


@pytest.mark.parametrize(
    ("selector", "prod", "staging", "diagnostic", "status"),
    [
        (":0", None, None, "expected a positive change number", 2),
        ("unknown:102", None, None, "Unknown Gerrit instance", 1),
        (":102", False, None, "Change not found", 1),
        ("102", True, True, "prod:102, staging:102", 1),
        ("102", True, "connection failed", "Could not verify a unique change", 1),
    ],
)
def test_board_add_rejects_entire_batch_if_a_selector_fails(
    config, add_to_board, capsys, selector, prod, staging, diagnostic, status
):
    before = config.changes_path.read_bytes()
    responses = {("gerrit.example.com", 101): True}
    if prod is not None:
        responses[("gerrit.example.com", 102)] = prod
    if staging is not None:
        responses[("gerrit-staging.example.com", 102)] = staging

    assert add_to_board(":101", selector, responses=responses) == status

    out, err = capsys.readouterr()
    assert not out
    assert diagnostic in err
    assert config.changes_path.read_bytes() == before


def test_board_add_keeps_existing_file_when_saving_fails(config, add_to_board, capsys, monkeypatch):
    _track(config, {"number": 101, "instance": "prod"})
    before = config.changes_path.read_bytes()

    def fail_replace(_path: Path, target: Path) -> Path:
        assert target == config.changes_path
        raise OSError("Could not replace the board file")

    monkeypatch.setattr(Path, "replace", fail_replace)

    assert add_to_board(":102", responses={("gerrit.example.com", 102): True}) == 1

    out, err = capsys.readouterr()
    assert not out
    assert "Could not replace the board file" in err
    assert config.changes_path.read_bytes() == before


def test_board_config_shows_effective_settings_without_secrets_or_board_access(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path.write_text(
        config_path.read_text() + 'port = 29418\nhttp_url = "https://gerrit.example.com"\nhttp_username = "account"\n'
        'http_password = "private-password"\nci_mongodb_uri = "mongodb://account:private-mongo@reports.example.com"\n'
        'plugins_enabled = ["ci_errors"]\n'
        '[plugin.ci_errors]\napi_key = "private-token"\naccess_key = "private-access"\n'
        '[plugin.ci_errors.staging]\nurl = "https://example.com"\n'
        '[plugin.inactive]\nsettings = "private-inactive"\n'
    )
    config_path.with_name("changes.json").write_text("invalid JSON")

    def reject_ssh(_self: SSHCommunication, _command: list[str]) -> SshResult:
        raise AssertionError("board --config must not query Gerrit")

    monkeypatch.setattr(SSHCommunication, "execute_ssh_request", reject_ssh)
    log_dir = config_path.with_name("log")
    for output_flags in ((), ("--json",)):
        assert _run_cli(monkeypatch, "-c", str(config_path), "board", "--config", *output_flags) == 0
        out, err = capsys.readouterr()
        assert not err
        assert "private-" not in out
        assert "29418" in out and "gerrit-staging.example.com" in out
        if output_flags:
            settings = json.loads(out)
            assert settings["config_path"] == str(config_path)
            assert settings["config"]["interval"] == 30
            assert settings["config"]["changes_file"] == str(config_path.with_name("changes.json"))
            assert settings["default_instance"] == "prod"
            staging = settings["instances"][1]
            assert staging["port"] == 29418
            assert staging["http_url"] == "https://gerrit.example.com"
            assert staging["http_password"] == "[redacted]"
            assert settings["plugins"]["staging"]["ci_errors"] == {
                "api_key": "[redacted]",
                "access_key": "[redacted]",
                "url": "https://example.com",
            }
            assert settings["plugins"]["prod"] == {}
    assert not log_dir.exists()


def test_board_config_preserves_the_selected_symlink_path(config_path, tmp_path, monkeypatch, capsys) -> None:
    alias = tmp_path / "other" / "alias.toml"
    alias.parent.mkdir()
    alias.symlink_to(config_path)
    assert _run_cli(monkeypatch, "-c", str(alias), "board", "--config", "--json") == 0
    settings = json.loads(capsys.readouterr().out)
    assert settings["config_path"] == str(alias)
    assert settings["config"]["changes_file"] == str(alias.with_name("changes.json"))


@pytest.mark.parametrize("args", [("--help",), ("board", "--help")])
def test_cli_help_describes_the_new_board_interface(
    args: tuple[str, ...], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["gcd", *args])

    with pytest.raises(SystemExit) as exit_info:
        app_module.main()

    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    for item in ("INDEX", "--comments", "--config", "--json", "-s") if "board" in args else ("add", "board"):
        assert item in out


@pytest.fixture
def active_row(config, live_runtime):
    record = {
        "number": 42,
        "instance": "staging",
        "project": "team/dashboard",
        "subject": "[green]Keep markup literal[/green]",
        "owner": {"name": "Jane Doe", "email": "jane@example.com"},
        "url": "https://example.com/c/42",
        "current_revision": "abc123",
        "current_patchset_number": 5,
        "ci_running_jobs": 2,
        "ci_passed_jobs": 4,
        "ci_failed_jobs": 1,
        "submitted": False,
        "abandoned": False,
        "is_wip": True,
        "comments": ["#review", "First line\nSecond line"],
        "approvals": [
            {"label": "Code-Review", "value": "2", "by": "Jane Reviewer"},
            {"label": "Verified", "value": "-1", "by": "CI"},
        ],
    }
    with LiveBoard(config.changes_path) as owner:
        owner.publish((b'{"number":91,"instance":"prod"}', json.dumps(record).encode()))
        yield record


def _run_cli(monkeypatch, *args: str) -> int:
    monkeypatch.setattr(sys, "argv", ["gcd", *args])
    with pytest.raises(SystemExit) as exc:
        app_module.main()
    return exc.value.code


def test_live_board_row_json_uses_active_board(config_path, active_row, monkeypatch, capsys):
    custom = config_path.with_name("settings#review.toml")
    config_path.rename(custom)

    def fail(*args, **kwargs):
        pytest.fail("live board row tried to load changes, cache, or Gerrit")

    monkeypatch.setattr(board, "Changes", fail)
    monkeypatch.setattr(board, "SshCache", fail)
    monkeypatch.setattr(SSHCommunication, "execute_ssh_request", fail)
    assert _run_cli(monkeypatch, f"--config={custom}", "board", "--json", "2") == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == [{**active_row, "indices": [2]}]
    assert not err


def test_live_board_row_details(config_path, active_row, monkeypatch, capsys):
    custom = config_path.with_name("board")
    config_path.rename(custom)
    monkeypatch.chdir(custom.parent)
    assert _run_cli(monkeypatch, "--conf", "board", "board", "2") == 0
    out, err = capsys.readouterr()
    panel_headers = [line for line in out.splitlines() if line.startswith("╭")]
    assert len(panel_headers) == 3
    for header, title in zip(panel_headers, ("Change details", "Tracked comments", "Approvals"), strict=True):
        assert title in header
    for value in (
        "Change details",
        "Index: 2",
        "Change: 42",
        "Instance: staging",
        "Patch set: 5",
        "Running CI jobs: 2",
        "Passed CI jobs: 4",
        "Failed CI jobs: 1",
        "Revision: abc123",
        "[green]Keep markup literal[/green]",
        "team/dashboard",
        "Jane Doe",
        "jane@example.com",
        "https://example.com/c/42",
        "Status: Open",
        "Work in progress: Yes",
        "#review",
        "First line",
        "Second line",
        "Code-Review: 2 (Jane Reviewer)",
        "Verified: -1 (CI)",
    ):
        assert value in out
    assert not err


def test_live_board_details_link_and_color_votes(config, active_row):
    output = StringIO()
    console = Console(file=output, force_terminal=True, color_system="standard", width=78)
    args = argparse.Namespace(row_index=2, json=False)

    assert run(config, args, console=console) == 0

    rendered = output.getvalue()
    assert ";https://example.com/c/42\x1b\\" in rendered
    assert "\x1b[32m2\x1b[0m" in rendered
    assert "\x1b[31m-1\x1b[0m" in rendered


def test_live_board_row_copies_gerrit_number(config_path, active_row, tmp_path, monkeypatch, capsys):
    helper = tmp_path / "wl-copy"
    clipboard = tmp_path / "clipboard"
    helper.write_text('#!/bin/sh\n/bin/cat > "$TEST_CLIPBOARD"\n')
    helper.chmod(0o700)
    monkeypatch.setenv("WAYLAND_DISPLAY", "test-display")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("TEST_CLIPBOARD", str(clipboard))

    assert _run_cli(monkeypatch, "-c", str(config_path), "board", "2", "-s", "--json") == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == [{**active_row, "indices": [2], "clipboard_copied": True}]
    assert not err
    assert clipboard.read_bytes() == b"42"


def test_live_board_row_clipboard_failure_preserves_details(config_path, active_row, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)

    assert _run_cli(monkeypatch, "-c", str(config_path), "board", "2", "-s") == 1
    out, err = capsys.readouterr()
    assert "Change: 42" in out
    assert "clipboard" in err


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (("0",), 2, "positive"),
        (("-1",), 2, "positive"),
        (("#1",), 2, "positive"),
        (("staging:42",), 2, "positive"),
        (("-s",), 2, "requires INDEX"),
        (("--comments",), 2, "requires INDEX"),
        (("12", "--reload"), 2, "--reload"),
        (("12", "--config"), 2, "--config"),
        (("--config", "--reload"), 2, "--config"),
        (("12",), 1, "not assigned"),
    ],
)
def test_live_board_row_errors(config_path, active_row, monkeypatch, capsys, args, code, message):
    assert _run_cli(monkeypatch, "-c", str(config_path), "board", *args, "--json") == code
    out, err = capsys.readouterr()
    assert not out
    assert message in err


def test_live_board_row_requires_a_running_tui(config_path, live_runtime, monkeypatch, capsys):
    assert _run_cli(monkeypatch, "-c", str(config_path), "board", "1", "--json") == 1
    out, err = capsys.readouterr()
    assert not out
    assert "No running TUI" in err


def test_live_board_row_missing_config_is_reported_on_stderr(tmp_path, monkeypatch, capsys):
    assert _run_cli(monkeypatch, "-c", str(tmp_path / "missing.toml"), "board", "1", "--json") == 1
    out, err = capsys.readouterr()
    assert not out
    assert "Config file not found" in err
