"""TC-001..006 — Changes persistence (data integrity)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from gcd.core import changes as changes_module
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


def test_external_append_preserves_both_existing_duplicate_rows(tmp_path: Path) -> None:
    path = tmp_path / "changes.json"
    first = {"number": 1, "instance": "prod", "comments": ["first"]}
    second = {"number": 1, "instance": "prod", "comments": ["second"], "waiting": True}
    _write_changes(path, [first, second])
    store = Changes(path)
    external = Changes(path)
    first_local, second_local = store.get_all()
    first_local.comments.append("local note")
    second_local.disabled = True
    external.append(TrackedChange(2, "prod"))
    assert external.save_changes()

    assert store.save_changes()
    assert store.get_all()[0] is first_local
    assert store.get_all()[1] is second_local
    assert json.loads(path.read_text()) == [
        {**first, "comments": ["first", "local note"]},
        {**second, "disabled": True},
        {"number": 2, "instance": "prod"},
    ]


def test_ambiguous_duplicate_edits_keep_both_disk_rows_and_unmatched_local_note(tmp_path: Path) -> None:
    path = tmp_path / "changes.json"
    base = {"number": 1, "instance": "prod", "comments": ["base"]}
    _write_changes(path, [base, base])
    store = Changes(path)
    first, _ = store.get_all()
    first.comments = ["local revision"]

    _write_changes(path, [{**base, "comments": ["disk revision"]}, base])
    _bump_mtime(path)

    assert store.save_changes()
    assert [ch.comments for ch in Changes(path).get_all()] == [["disk revision"], ["base"], ["local revision"]]
    assert len({id(ch) for ch in store.get_all()}) == 3


def test_unmatched_duplicate_edited_during_write_is_saved_without_reviving_removed_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "changes.json"
    duplicate = {"number": 42, "instance": "prod", "comments": ["base"]}
    dirty_row = {"number": 7, "instance": "prod"}
    purged_row = {"number": 8, "instance": "prod", "deleted": True}
    external_removal = {"number": 9, "instance": "prod"}
    _write_changes(path, [duplicate, duplicate, dirty_row, purged_row, external_removal])
    store = Changes(path)
    original, _, dirty, purged, removed = store.get_all()
    dirty.waiting = True
    store.remove_all_deleted()
    disk_edit = {**duplicate, "comments": ["disk edit"]}
    _write_changes(path, [disk_edit, duplicate, dirty_row, purged_row])
    _bump_mtime(path)

    write_json = changes_module.write_json

    def write_with_plugin_updates(path: Path, data: list[dict] | dict) -> None:
        with store.state_lock:
            original.comments.append("plugin note")
            purged.comments.append("do not restore locally purged row")
            removed.comments.append("do not restore externally removed row")
        write_json(path, data)

    with monkeypatch.context() as patches:
        patches.setattr(changes_module, "write_json", write_with_plugin_updates)
        assert store.save_changes()

    assert store.has_any_modified_changes()
    assert store.save_changes()
    assert json.loads(path.read_text()) == [
        disk_edit,
        duplicate,
        {**dirty_row, "waiting": True},
        {**duplicate, "comments": ["base", "plugin note"]},
    ]
    assert store.get_all()[-1] is original
    assert len({id(ch) for ch in store.get_all()}) == 4
    assert not store.has_any_modified_changes()


def test_in_flight_edit_to_unmatched_duplicate_after_clean_poll_is_saved(tmp_path: Path) -> None:
    path = tmp_path / "changes.json"
    duplicate = {"number": 42, "instance": "prod", "comments": ["base"]}
    _write_changes(path, [duplicate, duplicate])
    store = Changes(path)
    original = store.get_all()[0]
    edited = {**duplicate, "comments": ["disk edit"]}
    _write_changes(path, [edited, duplicate])
    _bump_mtime(path)

    assert store.refresh_changes()
    assert [ch.comments for ch in store.get_all()] == [["disk edit"], ["base"]]
    assert not store.has_any_modified_changes()
    with store.state_lock:
        original.comments.append("in-flight note")

    assert store.save_changes()
    assert json.loads(path.read_text()) == [edited, duplicate, {**duplicate, "comments": ["base", "in-flight note"]}]
    assert store.get_all()[-1] is original


def test_in_flight_note_to_deleted_duplicate_does_not_undo_purge_after_reload(tmp_path: Path) -> None:
    path = tmp_path / "changes.json"
    live = {"number": 42, "instance": "prod", "comments": ["live row"]}
    deleted = {"number": 42, "instance": "prod", "deleted": True, "comments": ["deleted row"]}
    _write_changes(path, [deleted, deleted, live])
    store = Changes(path)
    original = store.get_all()[0]
    edited = {**deleted, "comments": ["edited on disk"]}
    _write_changes(path, [edited, edited, live])
    _bump_mtime(path)

    assert store.refresh_changes()
    store.remove_all_deleted()
    with store.state_lock:
        original.comments.append("late plugin note")

    assert store.save_changes()
    assert json.loads(path.read_text()) == [live]


@pytest.mark.parametrize("restored", [False, True], ids=["still-deleted", "restored"])
def test_purge_preserves_an_unmatched_edited_duplicate(tmp_path: Path, restored: bool) -> None:
    path = tmp_path / "changes.json"
    live = {"number": 42, "instance": "prod", "comments": ["live row"]}
    deleted = {"number": 42, "instance": "prod", "deleted": True, "comments": ["deleted row"]}
    _write_changes(path, [live, deleted])
    store = Changes(path)
    store.remove_all_deleted()
    edited = {"number": 42, "instance": "prod", "comments": ["edited on disk"]}
    disk = [live, edited if restored else {**edited, "deleted": True}]
    _write_changes(path, disk)
    _bump_mtime(path)

    assert store.save_changes()
    assert json.loads(path.read_text()) == disk


@pytest.mark.parametrize("disk_change", ["edited", "restored", "same-id-addition"])
def test_purge_preserves_unmatched_duplicates_after_concurrent_edits(tmp_path: Path, disk_change: str) -> None:
    path = tmp_path / "changes.json"
    live = {"number": 42, "instance": "prod", "comments": ["live row"]}
    first = {"number": 42, "instance": "prod", "deleted": True, "comments": ["first deleted row"]}
    second = {**first, "comments": ["second deleted row"]}
    _write_changes(path, [live, first, second])
    store = Changes(path)
    store.remove_all_deleted()

    unrelated = {"number": 7, "instance": "prod"}
    first_edited = {**first, "comments": ["first disk edit"]}
    second_edited = {**second, "comments": ["second disk edit"]}
    disk = [live, first_edited, second_edited, unrelated]
    if disk_change == "restored":
        disk[2] = {"number": 42, "instance": "prod", "comments": ["restored on disk"]}
    elif disk_change == "same-id-addition":
        disk.insert(3, {**second, "comments": ["new duplicate"]})
    _write_changes(path, disk)
    _bump_mtime(path)

    assert store.save_changes()
    assert json.loads(path.read_text()) == disk


def test_purge_preserves_same_count_replacement_and_can_retry_after_reload(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "changes.json"
    live = {"number": 42, "instance": "prod", "comments": ["live row"]}
    first = {"number": 42, "instance": "prod", "deleted": True, "comments": ["first deleted row"]}
    second = {**first, "comments": ["second deleted row"]}
    _write_changes(path, [live, first, second])
    store = Changes(path)
    external = Changes(path)
    store.remove_all_deleted()

    external.get_all()[1].deleted = False
    external.get_all()[1].comments.append("restore note")
    external.remove_all_deleted()
    external.append(TrackedChange(42, "prod", deleted=True, comments=["new deleted row"]))
    assert external.save_changes()

    restored = {**live, "comments": ["first deleted row", "restore note"]}
    replacement = {**first, "comments": ["new deleted row"]}
    assert store.save_changes()
    assert json.loads(path.read_text()) == [live, restored, replacement]
    assert "ambiguous duplicate purge" in caplog.text

    reloaded = Changes(path)
    reloaded.remove_all_deleted()
    external = Changes(path)
    external.get_all()[1].comments.append("later edit")
    assert external.save_changes()

    assert reloaded.save_changes()
    assert json.loads(path.read_text()) == [
        live,
        {**restored, "comments": ["first deleted row", "restore note", "later edit"]},
    ]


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


def test_in_place_comment_edit_is_detected_without_a_modified_flag(tmp_path: Path) -> None:
    path = tmp_path / "changes.json"
    _write_changes(path, [{"number": 1, "instance": "prod", "comments": ["base"]}])
    store = Changes(path)
    store.get_all()[0].comments.append("plugin-note")

    assert store.save_changes()
    assert Changes(path).get_all()[0].comments == ["base", "plugin-note"]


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
