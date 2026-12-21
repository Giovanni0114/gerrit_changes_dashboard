"""TC-001..006 — Changes persistence (data integrity)."""

from __future__ import annotations

import json
import os

import pytest

from gcd.core.changes import Changes
from gcd.core.models import TrackedChange


def _write_changes(path, entries):
    path.write_text(json.dumps(entries, indent=2) + "\n")


def _bump_mtime(path):
    """Force a distinct mtime regardless of filesystem timestamp resolution."""
    future = os.stat(path).st_mtime + 10
    os.utime(path, (future, future))


def test_add_and_save_round_trips(tmp_path):
    # TC-001
    path = tmp_path / "changes.json"
    store = Changes(path)
    store.append(TrackedChange(number=123, instance="prod"))

    assert store.save_changes() is True

    reloaded = Changes(path)
    ch = reloaded.by_id(TrackedChange(number=123, instance="prod").id)
    assert ch is not None
    assert ch.number == 123
    assert ch.instance == "prod"


def test_save_is_noop_when_nothing_modified(tmp_path):
    # TC-002
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 1, "instance": "prod"}])
    store = Changes(path)

    assert store.save_changes() is False


def test_save_persists_when_dirty(tmp_path):
    # TC-003
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 7, "instance": "prod"}])
    store = Changes(path)

    ch = store.get_all()[0]
    ch.waiting = True  # tracked field -> marks modified

    assert store.save_changes() is True
    assert Changes(path).get_all()[0].waiting is True


def test_external_edit_is_detected(tmp_path):
    # TC-004
    path = tmp_path / "changes.json"
    store = Changes(path)
    assert store.is_file_changed() is False

    _write_changes(path, [{"number": 9, "instance": "prod"}])
    _bump_mtime(path)

    assert store.is_file_changed() is True


def test_conflicting_external_edit_merges_non_overlapping_fields(tmp_path):
    # TC-005
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 1, "instance": "prod"}])
    store = Changes(path)

    store.get_all()[0].waiting = True  # local change -> dirty

    _write_changes(path, [{"number": 1, "instance": "prod", "comments": ["external"]}])
    _bump_mtime(path)

    assert store.save_changes() is True
    assert store.had_external_merge is True

    reloaded = Changes(path).get_all()
    assert len(reloaded) == 1
    assert reloaded[0].waiting is True
    assert reloaded[0].comments == ["external"]


def test_concurrent_external_append_and_local_edit_both_survive(tmp_path):
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 1, "instance": "prod"}])
    store = Changes(path)
    store.get_all()[0].waiting = True

    _write_changes(path, [{"number": 1, "instance": "prod"}, {"number": 2, "instance": "prod"}])
    _bump_mtime(path)

    assert store.save_changes() is True
    assert [(ch.number, ch.waiting) for ch in store.get_all()] == [(1, True), (2, False)]
    assert [(ch.number, ch.waiting) for ch in Changes(path).get_all()] == [(1, True), (2, False)]


def test_concurrent_local_append_and_external_append_merge_without_duplicates(tmp_path):
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 1, "instance": "prod"}])
    store = Changes(path)
    store.append(TrackedChange(number=2, instance="prod"))
    store.append(TrackedChange(number=3, instance="prod"))

    _write_changes(
        path,
        [
            {"number": 1, "instance": "prod"},
            {"number": 2, "instance": "prod", "comments": ["from-cli"]},
            {"number": 4, "instance": "prod"},
        ],
    )
    _bump_mtime(path)

    assert store.save_changes() is True
    reloaded = Changes(path).get_all()
    assert [ch.number for ch in reloaded] == [1, 2, 4, 3]
    assert reloaded[1].comments == ["from-cli"]


def test_concurrent_purge_and_external_append_keeps_purge_and_new_change(tmp_path):
    path = tmp_path / "changes.json"
    _write_changes(
        path,
        [
            {"number": 1, "instance": "prod", "deleted": True},
            {"number": 2, "instance": "prod"},
        ],
    )
    store = Changes(path)
    store.remove_all_deleted()

    _write_changes(
        path,
        [
            {"number": 1, "instance": "prod", "deleted": True},
            {"number": 2, "instance": "prod"},
            {"number": 3, "instance": "prod"},
        ],
    )
    _bump_mtime(path)

    assert store.save_changes() is True
    assert [ch.number for ch in Changes(path).get_all()] == [2, 3]


def test_remove_all_deleted_is_noop_when_nothing_is_deleted(tmp_path):
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 1, "instance": "prod"}])
    store = Changes(path)

    store.remove_all_deleted()

    assert store.has_any_modified_changes() is False
    assert store.save_changes() is False


def test_external_deletion_is_preserved_during_merge(tmp_path):
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 1, "instance": "prod"}, {"number": 2, "instance": "prod"}])
    store = Changes(path)
    store.get_all()[0].waiting = True

    _write_changes(path, [{"number": 1, "instance": "prod"}])
    _bump_mtime(path)

    assert store.save_changes() is True
    reloaded = Changes(path).get_all()
    assert [(ch.number, ch.waiting) for ch in reloaded] == [(1, True)]


def test_concurrent_comment_appends_preserve_both_notes(tmp_path):
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 1, "instance": "prod", "comments": ["base"]}])
    store = Changes(path)
    local_change = store.get_all()[0]
    # Plugins mutate comments in place and mark modified explicitly.
    local_change.comments.append("plugin-note")
    local_change.modified = True

    _write_changes(path, [{"number": 1, "instance": "prod", "comments": ["base", "external-note"]}])
    _bump_mtime(path)

    assert store.save_changes() is True
    assert Changes(path).get_all()[0].comments == ["base", "external-note", "plugin-note"]


def test_corrupt_external_file_raises_without_overwriting_or_losing_dirty_state(tmp_path):
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 1, "instance": "prod"}])
    store = Changes(path)
    store.get_all()[0].waiting = True

    path.write_text("{broken json")
    _bump_mtime(path)

    with pytest.raises(json.JSONDecodeError):
        store.save_changes()

    assert path.read_text() == "{broken json"
    assert store.has_any_modified_changes() is True

    _write_changes(path, [{"number": 1, "instance": "prod"}, {"number": 2, "instance": "prod"}])
    _bump_mtime(path)

    assert store.save_changes() is True
    assert [(ch.number, ch.waiting) for ch in Changes(path).get_all()] == [(1, True), (2, False)]


def test_load_rejects_non_list_root(tmp_path):
    # TC-006
    path = tmp_path / "changes.json"
    path.write_text(json.dumps({"not": "a list"}))

    with pytest.raises(ValueError):
        Changes(path)


def test_at_returns_none_for_row_outside_visible_map(tmp_path):
    # Rows hidden by the layout (e.g. hide_tags) are not in the index map.
    changes = Changes(tmp_path / "changes.json")
    for number in (1, 2, 3):
        changes.append(TrackedChange(number, "prod"))
    changes.set_map([ch.id for ch in changes.get_all()][:2])

    assert changes.at(1).number == 2
    assert changes.at(2) is None
