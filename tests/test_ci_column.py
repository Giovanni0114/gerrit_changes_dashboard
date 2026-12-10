import argparse
import json
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from helpers import add
from pymongo.errors import ConnectionFailure
from rich.console import Console

from gcd.cli import board
from gcd.core.live_board import LiveBoard, lookup_row
from gcd.tui.app import App


def test_ci_column_is_hidden_without_a_mongodb_uri(app: App) -> None:
    tables, _ = app.make_tables()

    assert tables[0].columns[-1].header == "Approvals"


@pytest.mark.parametrize(
    ("passed", "running", "failed", "cell"),
    [
        (0, 0, 0, "0/0/0"),
        (3, 2, 1, "3/2/1"),
        (99, 99, 99, "99/99/99"),
        (100, 100, 100, "…/…/…"),
        (None, None, None, ""),
    ],
)
def test_ci_column_counts_running_and_failed_jobs_on_the_current_gerrit_patchset(
    app: App,
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    passed: int | None,
    running: int | None,
    failed: int | None,
    cell: str,
    live_runtime: Path,
) -> None:
    config_path.write_text(
        config_path.read_text().replace(
            "[instance.prod]", '[instance.prod]\nci_mongodb_uri = "mongodb://reports.example.com"'
        )
    )
    assert app.reload_config(force=True)
    add(app, 123, current_patchset_number=6)
    add(app, 123, "staging")
    app.gerrit_comm.query_response = {"subject": "Updated subject", "currentPatchSet": {"number": "7"}}

    client = MagicMock()
    aggregate = client.__enter__.return_value["test_results"]["gerrit_checks_job_report"].aggregate
    if running is None:
        aggregate.side_effect = ConnectionFailure("MongoDB unavailable")
    else:
        jobs = (
            [
                {"name": "unit-tests", "outcome": "passed"},
                {"name": "integration", "outcome": "running"},
                {"name": "[red]packaging", "outcome": "failed"},
                {"name": "unknown-result", "outcome": None},
            ]
            if passed == 3
            else []
        )
        aggregate.return_value.__enter__.return_value = (
            [{"_id": 123, "passed": passed, "running": running, "failed": failed, "jobs": jobs}] if passed else []
        )
    mongo_client = MagicMock(return_value=client)
    monkeypatch.setattr("pymongo.MongoClient", mongo_client)

    app._bg_refresh()
    tables, _ = app.make_tables()

    with LiveBoard(app.changes.path) as owner:
        app._live_board = owner
        live = MagicMock()
        live.console.is_terminal = True
        live.console.is_dumb_terminal = False
        app.needs_visual_update = True
        app.visual_update_if_needed(live)
        record = lookup_row(app.changes.path, 1)
        assert record.get("ci_passed_jobs") == passed
        assert record["ci_running_jobs"] == running
        assert record.get("ci_failed_jobs") == failed

        output = StringIO()
        args = argparse.Namespace(row_index=1, json=False)
        assert board.run(app.config, args, console=Console(file=output, width=100)) == 0
        rendered = output.getvalue()
        if passed == 3:
            assert any("CI jobs" in line for line in rendered.splitlines() if line.startswith("╭"))
            headings = next(line for line in rendered.splitlines() if "Good jobs" in line)
            assert headings.index("Good jobs") < headings.index("Running jobs") < headings.index("Failed jobs")
            job_row = next(line for line in rendered.splitlines() if "unit-tests" in line)
            assert job_row.index("unit-tests") < job_row.index("integration") < job_row.index("[red]packaging")
            assert "unknown-result" not in rendered
            args.json = True
            assert board.run(app.config, args) == 0
            assert json.loads(capsys.readouterr().out)[0]["ci_job_names"] == {
                "passed": ["unit-tests"],
                "running": ["integration"],
                "failed": ["[red]packaging"],
            }
        else:
            assert not any("CI jobs" in line for line in rendered.splitlines() if line.startswith("╭"))

    assert str(next(iter(tables[0].columns[3].cells))) == "Updated subject"
    ci_column = tables[0].columns[-1]
    assert ci_column.header == "CI"
    assert ci_column.width == 8
    assert [str(value) for value in ci_column.cells] == [cell, ""]
    if cell:
        green, red = next(iter(ci_column.cells)).spans
        assert (green.start, green.end, green.style) == (0, cell.index("/"), "green")
        assert (red.start, red.end, red.style) == (cell.rindex("/") + 1, len(cell), "red")
    assert mongo_client.call_args.args == ("mongodb://reports.example.com",)
    aggregate.assert_called_once()
    pipeline = aggregate.call_args.args[0]
    assert pipeline[:3] == [
        {"$match": {"$or": [{"changenumber": 123, "patchsetnr": {"$in": [7, "7"]}}]}},
        {"$sort": {"job_nr": -1, "updated_on": -1, "_id": -1}},
        {
            "$group": {
                "_id": {"change": "$changenumber", "job": {"$ifNull": ["$job_name", "$_id"]}},
                "job_name": {"$first": "$job_name"},
                "job_status": {"$first": "$job_status"},
                "log_categories": {"$first": {"$ifNull": ["$logs.category", []]}},
            }
        },
    ]
