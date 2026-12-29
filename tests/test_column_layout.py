"""Tests for [columns] config options, hiding TUI columns, and by_age layout."""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from helpers import add
from rich.console import Console

from gcd.cli import board_config
from gcd.core.config import AppConfig, ColumnsConfig, Layout, generate_example_config
from gcd.core.live_board import LiveBoard, lookup_row
from gcd.core.models import TrackedChange
from gcd.tui.app import App
from gcd.tui.display import build_table


def _write_config(tmp_path: Path, *, leading: str = "", config_extra: str = "", trailing: str = "") -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f"{leading}"
        "[config]\n"
        "default_port = 22\n"
        'default_email = "t@e.com"\n'
        'changes_file = "./changes.json"\n'
        'cache_file = "./cache.json"\n'
        'log_dir = "./log"\n'
        f"{config_extra}"
        "\n[instance.prod]\n"
        'host = "gerrit.example.com"\n'
        f"{trailing}",
        encoding="utf-8",
    )
    return cfg


def test_columns_default_to_visible(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)

    config = AppConfig(cfg)

    assert config.columns == ColumnsConfig(hide_ci=False, hide_age=False)


def test_columns_parse_booleans(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path, trailing="\n[columns]\nhide_ci = true\nhide_age = true\n")

    config = AppConfig(cfg)

    assert config.columns == ColumnsConfig(hide_ci=True, hide_age=True)


@pytest.mark.parametrize(
    ("leading", "trailing", "match"),
    [
        ('columns = "bad"\n\n', "", "columns"),
        ("", '\n[columns]\nhide_ci = "true"\n', "hide_ci"),
        ("", "\n[columns]\nhide_ci = 1\n", "hide_ci"),
        ("", '\n[columns]\nhide_age = "false"\n', "hide_age"),
        ("", "\n[columns]\nhide_age = []\n", "hide_age"),
    ],
)
def test_columns_reject_invalid_values(tmp_path: Path, leading: str, trailing: str, match: str) -> None:
    cfg = _write_config(tmp_path, leading=leading, trailing=trailing)

    with pytest.raises(ValueError, match=match):
        AppConfig(cfg)


def test_by_age_layout_is_enabled_when_age_column_is_shown(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path, config_extra='default_layout = "by_age"\n')

    config = AppConfig(cfg)

    assert config.layout == Layout.AGE
    seen = [config.layout]
    for _ in range(len(list(Layout))):
        seen.append(config.next_layout())
    assert set(seen) == set(Layout)
    assert seen[-1] == Layout.AGE


def test_by_age_layout_is_skipped_and_falls_back_when_age_is_hidden(tmp_path: Path) -> None:
    cfg = _write_config(
        tmp_path,
        config_extra='default_layout = "by_age"\n',
        trailing="\n[columns]\nhide_age = true\n",
    )

    config = AppConfig(cfg)

    assert config.layout == Layout.DEFAULT
    seen = [config.layout]
    expected = [layout for layout in Layout if layout is not Layout.AGE]
    for _ in range(len(expected)):
        seen.append(config.next_layout())
    assert Layout.AGE not in seen
    assert seen[:-1] == expected
    assert seen[-1] == Layout.DEFAULT


def test_example_config_includes_columns_and_by_age(tmp_path: Path) -> None:
    cfg = tmp_path / "example.toml"

    generate_example_config(cfg)

    content = cfg.read_text(encoding="utf-8")
    assert "# [columns]" in content
    assert "# hide_ci = false" in content
    assert "# hide_age = false" in content
    assert "by_age" in content


def test_build_table_omits_age_column_when_hidden() -> None:
    changes = [
        TrackedChange(
            number=101,
            instance="prod",
            project="team/repo",
            subject="Hide age column",
            comments=["#tag"],
            updated_at=999_000,
        )
    ]

    table = build_table(changes, show_age=False, now=1_000_000.0)

    assert [col.header for col in table.columns] == ["idx", "Number", "Project", "Subject", "Comments", "Approvals"]
    assert [col._cells[0].plain for col in table.columns] == [
        "1",
        "101",
        "team/repo",
        "Hide age column",
        "#tag",
        "",
    ]


def test_app_hides_age_column_and_skips_by_age_layout(app: App, config_path: Path) -> None:
    config_path.write_text(config_path.read_text() + "\n[columns]\nhide_age = true\n", encoding="utf-8")
    assert app.reload_config(force=True)
    add(app, 10, updated_at=1_000_000)

    tables, _ = app.make_tables()

    assert "Age" not in [col.header for col in tables[0].columns]
    for _ in range(len(list(Layout)) + 1):
        assert app.config.next_layout() is not Layout.AGE


def test_app_hide_ci_omits_column_skips_mongodb_and_publishes_null_counts(
    app: App,
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    live_runtime: Path,
) -> None:
    config_path.write_text(
        config_path.read_text().replace(
            "[instance.prod]", '[instance.prod]\nci_mongodb_uri = "mongodb://reports.example.com"'
        )
        + "\n[columns]\nhide_ci = true\n",
        encoding="utf-8",
    )
    assert app.reload_config(force=True)
    add(app, 123, current_patchset_number=7)
    app.gerrit_comm.query_response = {"subject": "Test", "currentPatchSet": {"number": "7"}}

    mongo_client = MagicMock(side_effect=AssertionError("hide_ci = true must not query MongoDB"))
    monkeypatch.setattr("pymongo.MongoClient", mongo_client)

    app._bg_refresh()
    tables, _ = app.make_tables()

    assert "CI" not in [col.header for col in tables[0].columns]
    mongo_client.assert_not_called()

    with LiveBoard(app.changes.path) as owner:
        app._live_board = owner
        live = MagicMock()
        live.console.is_terminal = True
        live.console.is_dumb_terminal = False
        app.needs_visual_update = True
        app.visual_update_if_needed(live)

        record = lookup_row(app.changes.path, 1)
        assert record["ci_passed_jobs"] is None
        assert record["ci_running_jobs"] is None
        assert record["ci_failed_jobs"] is None


def test_app_hot_reload_to_hide_ci_clears_ci_counts_and_hides_column(
    app: App,
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_text = config_path.read_text().replace(
        "[instance.prod]", '[instance.prod]\nci_mongodb_uri = "mongodb://reports.example.com"'
    )
    config_path.write_text(base_text, encoding="utf-8")
    assert app.reload_config(force=True)
    add(app, 123, current_patchset_number=7)
    app.gerrit_comm.query_response = {"subject": "Test", "currentPatchSet": {"number": "7"}}

    client = MagicMock()
    aggregate = client.__enter__.return_value["test_results"]["gerrit_checks_job_report"].aggregate
    aggregate.return_value.__enter__.return_value = [
        {"_id": 123, "total": 1, "jobs": [{"name": "unit", "status": "RUNNING", "log_categories": []}]}
    ]
    mongo_client = MagicMock(return_value=client)
    monkeypatch.setattr("pymongo.MongoClient", mongo_client)

    app._bg_refresh()
    tables, _ = app.make_tables()
    assert tables[0].columns[-1].header == "CI"
    assert mongo_client.call_count == 1

    config_path.write_text(base_text + "\n[columns]\nhide_ci = true\n", encoding="utf-8")
    assert app.reload_config(force=True)
    assert app._ci_counts == {}

    tables, _ = app.make_tables()
    assert "CI" not in [col.header for col in tables[0].columns]

    app._bg_refresh(refresh_gerrit=False)
    assert mongo_client.call_count == 1
    assert app._ci_counts == {}


def test_app_by_age_layout_sorts_youngest_to_oldest_with_unknown_last(app: App) -> None:
    add(app, 1, updated_at=100)
    add(app, 2, updated_at=None)
    add(app, 3, updated_at=300)
    add(app, 4, updated_at=200)
    add(app, 5, updated_at=200)
    add(app, 6, updated_at=None)
    app.config.layout = Layout.AGE

    tables, row_ids = app.make_tables()

    assert len(tables) == 1
    assert tables[0].title == "by age"
    assert [row_id.number for row_id in row_ids] == [3, 4, 5, 1, 2, 6]


def test_board_config_shows_columns_in_text_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = _write_config(tmp_path, trailing="\n[columns]\nhide_ci = true\nhide_age = false\n")
    config = AppConfig(cfg)

    output = StringIO()
    board_config.show(config, Console(file=output, force_terminal=False, width=100), json_output=False)
    rendered = output.getvalue()
    assert "Columns" in rendered
    assert "hide_ci" in rendered
    assert "hide_age" in rendered

    board_config.show(config, Console(file=StringIO(), force_terminal=False, width=100), json_output=True)
    payload = json.loads(capsys.readouterr().out)
    assert payload["columns"] == {"hide_ci": True, "hide_age": False}
