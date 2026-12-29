import json
import os
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from weakref import ReferenceType, ref

from gcd.core.json_file import lock_file, write_json
from gcd.core.logs import app_logger
from gcd.core.models import ChangeIdentifier, TrackedChange

_logger = app_logger()
SUBMIT_READY_NOTE = "READY TO SUBMIT"


def _file_version(stat: os.stat_result) -> tuple[int, int, int]:
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


@dataclass(frozen=True)
class _PersistedFields:
    waiting: bool
    disabled: bool
    deleted: bool
    comments: tuple[str, ...]

    @classmethod
    def from_change(cls, ch: TrackedChange) -> "_PersistedFields":
        return cls(
            waiting=ch.waiting,
            disabled=ch.disabled,
            deleted=ch.deleted,
            comments=tuple(ch.comments),
        )


_EMPTY_FIELDS = _PersistedFields(waiting=False, disabled=False, deleted=False, comments=())


@dataclass(frozen=True)
class _Entry:
    change: TrackedChange
    fields: _PersistedFields


@dataclass
class _UnmatchedEntry:
    reference: ReferenceType[TrackedChange]
    fields: _PersistedFields
    edited: TrackedChange | None = None


def _match_disk_rows(base: list[_Entry], disk: list[tuple[int, _Entry]]) -> dict[int, _Entry]:
    unchanged = [entry.fields for entry in base] == [entry.fields for _, entry in disk]
    if unchanged or len(base) == len(disk) == 1:
        # With no changes to the duplicate group, original occurrence order
        # is stable. A single row per side needs no other identifying data.
        return {index: original for original, (index, _) in zip(base, disk, strict=True)}

    # Historical duplicate rows have no persistent row ID. In an edited
    # group, match only unique, exact baseline rows rather than guessing.
    by_fields = {entry.fields: entry for entry in base}
    base_counts = Counter(entry.fields for entry in base)
    disk_counts = Counter(entry.fields for _, entry in disk)
    return {
        index: by_fields[entry.fields]
        for index, entry in disk
        if base_counts[entry.fields] == disk_counts[entry.fields] == 1
    }


def _merge_comment_appends(existing: tuple[str, ...], additions: tuple[str, ...]) -> tuple[str, ...]:
    if SUBMIT_READY_NOTE in existing:
        additions = tuple(comment for comment in additions if comment != SUBMIT_READY_NOTE)
    return (*existing, *additions)


def _merge_comments(
    base: tuple[str, ...],
    local: tuple[str, ...],
    disk: tuple[str, ...],
) -> tuple[str, ...]:
    if local == base:
        return disk
    if disk == base or local == disk:
        return local
    if len(local) >= len(base) and local[: len(base)] == base:
        return _merge_comment_appends(disk, local[len(base) :])
    if len(disk) >= len(base) and disk[: len(base)] == base:
        return _merge_comment_appends(local, disk[len(base) :])
    _logger.warning("conflicting comment edits in changes file; keeping local comments")
    return local


def _merge_fields(
    base: _PersistedFields,
    local: _PersistedFields,
    disk: _PersistedFields,
) -> _PersistedFields:
    return _PersistedFields(
        waiting=local.waiting if local.waiting != base.waiting else disk.waiting,
        disabled=local.disabled if local.disabled != base.disabled else disk.disabled,
        deleted=local.deleted if local.deleted != base.deleted else disk.deleted,
        comments=_merge_comments(base.comments, local.comments, disk.comments),
    )


def _serialize_fields(ch: TrackedChange, fields: _PersistedFields) -> dict[str, object]:
    change: dict[str, object] = {
        "number": ch.number,
        "instance": ch.instance,
    }
    if fields.waiting:
        change["waiting"] = fields.waiting
    if fields.disabled:
        change["disabled"] = fields.disabled
    if fields.deleted:
        change["deleted"] = fields.deleted
    if fields.comments:
        change["comments"] = list(fields.comments)
    return change


def _read_changes(path: Path) -> tuple[list[TrackedChange], tuple[int, int, int]]:
    new_changes: list[TrackedChange] = []
    with path.open(encoding="utf-8") as file:
        version = _file_version(os.fstat(file.fileno()))
        data = json.load(file)
    if not isinstance(data, list):
        raise ValueError(f"Changes json file {path} is not a list")

    for entry in data:
        try:
            number = int(entry.get("number"))
        except (ValueError, TypeError) as ex:
            raise ValueError(f"Invalid number for change entry: {entry}") from ex

        instance = entry.get("instance", "default")
        new_changes.append(
            TrackedChange(
                number=number,
                instance=instance,
                waiting=bool(entry.get("waiting", False)),
                disabled=bool(entry.get("disabled", False)),
                deleted=bool(entry.get("deleted", False)),
                comments=list(entry.get("comments", [])),
            )
        )
    return new_changes, version


class Changes:
    path: Path
    _changes: list[TrackedChange]

    _loaded_version: tuple[int, int, int]
    _list_dirty: bool
    _index_map: list
    _baseline: dict[int, _Entry]
    had_external_merge: bool

    def __init__(self, path: Path) -> None:
        self.path = path
        # List operations serialize with file I/O. Background field updates
        # only take state_lock and can proceed while reads and writes block.
        self._list_lock = Lock()
        self.state_lock = Lock()
        self._accepts_background_updates = True
        self._changes = []
        self._index_map = []
        self._baseline = {}
        self._unmatched: dict[int, _UnmatchedEntry] = {}
        self.had_external_merge = False

        self._list_dirty = False

        if not self.path.exists() or self.path.stat().st_size == 0:
            with lock_file(self.path) as target:
                if not target.exists() or target.stat().st_size == 0:
                    write_json(target, [])

        self.load_changes()

    def is_file_changed(self) -> bool:
        try:
            return _file_version(self.path.stat()) != self._loaded_version
        except OSError:
            return True

    def has_any_modified_changes(self) -> bool:
        with self.state_lock:
            return self._has_local_edits(self._snapshot_fields()) or self._has_unmatched_edits()

    @contextmanager
    def background_update(self, ch: TrackedChange) -> Iterator[bool]:
        """Lock a background field update and retain any edited, unmatched row."""
        with self.state_lock:
            if not self._accepts_background_updates:
                yield False
                return
            try:
                yield True
            finally:
                pending = self._unmatched.get(id(ch))
                if pending is not None and pending.reference() is ch:
                    # The callback may have held the last strong reference.
                    pending.edited = ch if _PersistedFields.from_change(ch) != pending.fields else None

    def _snapshot_fields(self) -> dict[int, _PersistedFields]:
        tracked = {key: entry.change for key, entry in self._baseline.items()}
        tracked.update((id(ch), ch) for ch in self._changes)
        return {key: _PersistedFields.from_change(ch) for key, ch in tracked.items()}

    def _has_local_edits(self, snapshots: dict[int, _PersistedFields]) -> bool:
        return self._list_dirty or any(
            ch.modified or snapshots[id(ch)] != self._baseline[id(ch)].fields for ch in self._changes
        )

    def _pending_unmatched(self) -> Iterator[tuple[TrackedChange, _UnmatchedEntry]]:
        for entry in self._unmatched.values():
            if (ch := entry.edited or entry.reference()) is not None:
                yield ch, entry

    def _has_unmatched_edits(self) -> bool:
        return any(_PersistedFields.from_change(ch) != entry.fields for ch, entry in self._pending_unmatched())

    def _recover_unmatched_edits(self, disk_changes: list[TrackedChange] | None = None) -> None:
        if not self._unmatched:
            return
        eligible = {ch.id for ch in self._changes}
        if disk_changes is not None:
            eligible.intersection_update(ch.id for ch in disk_changes)
        remaining = {}
        for ch, entry in self._pending_unmatched():
            if ch.id not in eligible:
                continue
            if _PersistedFields.from_change(ch) == entry.fields:
                entry.edited = None
                remaining[id(ch)] = entry
            else:
                _logger.warning("ambiguous duplicate change %s; keeping local edits as a separate row", ch.id)
                self._changes.append(ch)
                self._list_dirty = True
        self._unmatched = remaining

    # --- utils ---

    def count(self) -> int:
        return len(self._changes)

    def visible_count(self) -> int:
        return len(self._index_map)

    def visible_ids(self) -> frozenset[ChangeIdentifier]:
        return frozenset(self._index_map)

    def append(self, ch: TrackedChange) -> None:
        with self._list_lock, self.state_lock:
            self._changes.append(ch)
            self._list_dirty = True

    def at(self, idx: int) -> TrackedChange | None:
        if idx < 0 or idx >= len(self._index_map):
            return None

        ch_id = self._index_map[idx]
        for ch in self._changes:
            if ch.id == ch_id:
                return ch

        return None

    def by_id(self, ch_id: ChangeIdentifier) -> TrackedChange | None:
        for ch in self._changes:
            if ch.id == ch_id:
                return ch

        return None

    def set_map(self, map: list) -> None:
        self._index_map = map

    # --- getters ---

    def get_all(self) -> list[TrackedChange]:
        return self._changes

    def retained_changes(self) -> tuple[TrackedChange, ...]:
        """Snapshot tracked and recoverable detached rows. Caller holds state_lock."""
        return (*self._changes, *(ch for ch, _ in self._pending_unmatched()))

    def get_running(self):
        """non-submitted && non-abandoned && non-wip && non-deleted && non-disabled"""
        return [ch for ch in self._changes if ch.is_running()]

    def get_active(self):
        """non-submitted && non-abandoned && non-wip && non-deleted"""
        return [ch for ch in self._changes if ch.is_active()]

    def get_disabled(self):
        return [ch for ch in self._changes if ch.disabled]

    def get_submitted(self):
        return [ch for ch in self._changes if ch.submitted]

    def get_deleted(self):
        return [ch for ch in self._changes if ch.deleted]

    def get_all_tags(self) -> set[str]:
        return set(ch.tags for ch in self._changes if ch.tags)

    def get_all_tag_comments(self) -> set[str]:
        return {tag for ch in self._changes for tag in ch.tag_comments}

    def get_all_per_tag(self) -> dict[str, list[TrackedChange]]:
        per_tag = {"no tags": []}
        for ch in self._changes:
            if ch.tags is None:
                per_tag["no tags"].append(ch)
            elif ch.tags in per_tag:
                per_tag[ch.tags].append(ch)
            else:
                per_tag[ch.tags] = [ch]

        return per_tag

    def get_all_per_project(self) -> dict[str | None, list[TrackedChange]]:
        per_project = {}
        for ch in self._changes:
            if ch.project in per_project:
                per_project[ch.project].append(ch)
            else:
                per_project[ch.project] = [ch]

        return per_project

    # --- operations ---

    def remove_all_deleted(self) -> None:
        with self._list_lock, self.state_lock:
            remaining = [ch for ch in self._changes if not ch.deleted]
            if len(remaining) != len(self._changes):
                self._changes = remaining
                self._list_dirty = True
            if self._unmatched:
                remaining_ids = {ch.id for ch in remaining}
                self._unmatched = {
                    id(ch): entry
                    for ch, entry in self._pending_unmatched()
                    if not ch.deleted and ch.id in remaining_ids
                }

    # --- changes file rw ---

    def load_changes(self) -> None:
        with self._list_lock, self.state_lock:
            new_changes, version = _read_changes(self.path)
            entries = [_Entry(ch, _PersistedFields.from_change(ch)) for ch in new_changes]
            self._unmatched.clear()
            self._apply_entries(entries, version, {})
            self.had_external_merge = False

    def _merge_with_disk(
        self,
        disk_changes: list[TrackedChange],
        local_entries: list[_Entry],
        before_io: dict[int, _PersistedFields],
        before_write: dict[int, _PersistedFields],
    ) -> tuple[list[_Entry], list[_Entry]]:
        disk_by_id: dict[ChangeIdentifier, list[tuple[int, _Entry]]] = defaultdict(list)
        base_by_id: dict[ChangeIdentifier, list[_Entry]] = defaultdict(list)
        added_by_id: dict[ChangeIdentifier, list[_Entry]] = defaultdict(list)
        local_keys = {id(entry.change) for entry in local_entries}
        purged_keys = self._baseline.keys() - local_keys
        disk_entries = [_Entry(ch, _PersistedFields.from_change(ch)) for ch in disk_changes]
        for index, entry in enumerate(disk_entries):
            disk_by_id[entry.change.id].append((index, entry))
        for entry in self._baseline.values():
            base_by_id[entry.change.id].append(entry)
        for entry in local_entries:
            if id(entry.change) not in self._baseline:
                added_by_id[entry.change.id].append(entry)

        matches: dict[int, _Entry] = {}
        for change_id, disk_rows in disk_by_id.items():
            if base_rows := base_by_id.get(change_id):
                group_matches = _match_disk_rows(base_rows, disk_rows)
                matches.update(group_matches)
                if len(group_matches) < len(disk_rows):
                    matched_keys = {id(entry.change) for entry in group_matches.values()}
                    unmatched_keys = {id(entry.change) for entry in base_rows} - matched_keys
                    if unmatched_keys & purged_keys:
                        _logger.warning(
                            "ambiguous duplicate purge for change %s; keeping unmatched disk rows", change_id
                        )
            elif len(disk_rows) == 1 and len(added_by_id[change_id]) == 1:
                # The only row with this identity was added on both sides.
                new_local = added_by_id[change_id][0]
                matches[disk_rows[0][0]] = _Entry(new_local.change, _EMPTY_FIELDS)

        merged: list[_Entry] = []
        seen: set[int] = set()
        for index, disk in enumerate(disk_entries):
            if (base := matches.get(index)) is None:
                merged.append(disk)
                continue
            key = id(base.change)
            seen.add(key)
            # A disk restore of a previously saved deletion wins over purge.
            restored_on_disk = base.fields.deleted and not disk.fields.deleted
            if key in purged_keys and not restored_on_disk:
                continue
            pending = before_io.get(key, before_write[key])
            fields = _merge_fields(base.fields, pending, disk.fields)
            # A local transition may return a field to its baseline value
            # while we wait for the file lock or read the disk.
            if before_write[key] != pending:
                fields = _merge_fields(pending, before_write[key], fields)
            merged.append(_Entry(base.change, fields))

        unmatched: list[_Entry] = []
        for local in local_entries:
            key = id(local.change)
            if key in seen:
                continue
            original = self._baseline.get(key)
            if original is None:
                merged.append(local)
            elif local.change.id in disk_by_id:
                if local.fields != original.fields or local.fields != before_io[key]:
                    # Keep both the disk rows and this locally edited occurrence.
                    _logger.warning(
                        "ambiguous duplicate change %s; keeping local edits as a separate row", local.change.id
                    )
                    merged.append(local)
                else:
                    unmatched.append(local)

        return merged, unmatched

    def _apply_entries(
        self,
        entries: list[_Entry],
        version: tuple[int, int, int],
        snapshots: dict[int, _PersistedFields],
        unmatched: Iterable[_Entry] = (),
    ) -> None:
        self._loaded_version = version
        self._changes = [entry.change for entry in entries]
        self._baseline = {id(entry.change): entry for entry in entries}
        self._list_dirty = False
        for entry in entries:
            ch = entry.change
            persisted = entry.fields
            current = _PersistedFields.from_change(ch)
            before_io = snapshots.get(id(ch), current)
            # Only replay differences from the write snapshot. Edits made
            # during the write remain in memory and dirty against the disk.
            live = _merge_fields(before_io, current, persisted)
            if live.waiting != current.waiting:
                ch.waiting = live.waiting
            if live.disabled != current.disabled:
                ch.disabled = live.disabled
            if live.deleted != current.deleted:
                ch.deleted = live.deleted
            if live.comments != current.comments:
                ch.comments = list(live.comments)
            ch.modified = live != persisted

        # Clean unmatched rows stay off the board, but a refresh or plugin
        # still holding one may edit it during the write or after reload.
        self._unmatched.update(
            (id(entry.change), _UnmatchedEntry(ref(entry.change), entry.fields)) for entry in unmatched
        )
        self._recover_unmatched_edits()

    def save_changes(self) -> bool:
        wrote, _ = self._sync(reload_external=False)
        return wrote

    def save_changes_on_exit(self) -> None:
        try:
            self.save_changes()
        finally:
            # Close admission before draining the edits received during the
            # first save. In-flight network requests can finish independently.
            with self.state_lock:
                self._accepts_background_updates = False
        self.save_changes()

    def refresh_changes(self) -> bool:
        """Save pending edits and apply external changes without replacing matched rows."""
        _, reloaded = self._sync(reload_external=True)
        return reloaded

    def _sync(self, *, reload_external: bool) -> tuple[bool, bool]:
        with self._list_lock:
            self.had_external_merge = False
            with self.state_lock:
                before_io = self._snapshot_fields()
                dirty_before_io = self._has_local_edits(before_io) or self._has_unmatched_edits()
            if not dirty_before_io and not (reload_external and self.is_file_changed()):
                return False, False

            with lock_file(self.path) as target:
                disk = _read_changes(target) if self.is_file_changed() else None
                with self.state_lock:
                    self._recover_unmatched_edits(disk[0] if disk is not None else None)
                    before_write = self._snapshot_fields()
                    dirty = self._has_local_edits(before_write)
                    local = [_Entry(ch, before_write[id(ch)]) for ch in self._changes]
                    unmatched: list[_Entry] = []
                    if disk is not None:
                        entries, unmatched = self._merge_with_disk(disk[0], local, before_io, before_write)
                        # Even a transition back to baseline may still have
                        # changed the result relative to the latest file.
                        dirty = dirty or any(before_write[key] != fields for key, fields in before_io.items())
                    else:
                        entries = local
                    if not dirty:
                        if reload_external and disk is not None:
                            self._apply_entries(entries, disk[1], before_write, unmatched)
                            return False, True
                        return False, False

                write_json(target, [_serialize_fields(entry.change, entry.fields) for entry in entries])
                with self.state_lock:
                    self._apply_entries(entries, _file_version(target.stat()), before_write, unmatched)
                self.had_external_merge = disk is not None
                if self.had_external_merge:
                    _logger.info("merged concurrent changes in %s", target)
                return True, self.had_external_merge
