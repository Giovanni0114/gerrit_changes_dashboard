from pathlib import Path
from unittest.mock import MagicMock

import pytest
from helpers import add
from pymongo.errors import ConnectionFailure

from gcd.core.live_board import LiveBoard, lookup_row
from gcd.tui.app import App


def test_ci_column_is_hidden_without_a_mongodb_uri(app: App) -> None:
    tables, _ = app.make_tables()

    assert tables[0].columns[-1].header == "Approvals"


@pytest.mark.parametrize(("count", "cell"), [(0, "0"), (2, "2"), (99, "99"), (100, "…"), (None, "")])
def test_ci_column_counts_running_jobs_on_the_current_gerrit_patchset(
    app: App, config_path: Path, monkeypatch: pytest.MonkeyPatch, count: int | None, cell: str, live_runtime: Path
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
    if count is None:
        aggregate.side_effect = ConnectionFailure("MongoDB unavailable")
    else:
        aggregate.return_value.__enter__.return_value = [{"_id": 123, "count": count}] if count else []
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
        assert lookup_row(app.changes.path, 1)["ci_running_jobs"] == count

    assert str(next(iter(tables[0].columns[3].cells))) == "Updated subject"
    ci_column = tables[0].columns[-1]
    assert ci_column.header == "CI"
    assert ci_column.width == 2
    assert [str(value) for value in ci_column.cells] == [cell, ""]
    assert mongo_client.call_args.args == ("mongodb://reports.example.com",)
    aggregate.assert_called_once_with(
        [
            {
                "$match": {
                    "job_status": "RUNNING",
                    "$or": [{"changenumber": 123, "patchsetnr": {"$in": [7, "7"]}}],
                }
            },
            {"$group": {"_id": "$changenumber", "count": {"$sum": 1}}},
        ]
    )
