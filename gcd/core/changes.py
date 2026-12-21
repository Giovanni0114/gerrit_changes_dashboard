import json
import os
from dataclasses import dataclass
from pathlib import Path

from gcd.core.json_file import lock_file, write_json
from gcd.core.logs import app_logger
from gcd.core.models import ChangeIdentifier, TrackedChange

_logger = app_logger()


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
        return (*disk, *local[len(base) :])
    if len(disk) >= len(base) and disk[: len(base)] == base:
        return (*local, *disk[len(base) :])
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
    _baseline: dict[ChangeIdentifier, _PersistedFields]
    _added_ids: set[ChangeIdentifier]
    _removed_ids: set[ChangeIdentifier]
    had_external_merge: bool

    def __init__(self, path: Path) -> None:
        self.path = path
        self._changes = []
        self._index_map = []
        self._baseline = {}
        self._added_ids = set()
        self._removed_ids = set()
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
        return self._list_dirty or any(ch.modified for ch in self._changes)

    # --- utils ---

    def count(self) -> int:
        return len(self._changes)

    def visible_count(self) -> int:
        return len(self._index_map)

    def visible_ids(self) -> frozenset[ChangeIdentifier]:
        return frozenset(self._index_map)

    def append(self, ch: TrackedChange) -> None:
        self._changes.append(ch)
        self._added_ids.add(ch.id)
        self._removed_ids.discard(ch.id)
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

    def remove_all_deleted(self):
        removed = [ch.id for ch in self._changes if ch.deleted]
        if not removed:
            return
        self._removed_ids.update(removed)
        self._added_ids.difference_update(removed)
        self._changes = [ch for ch in self._changes if not ch.deleted]
        self._list_dirty = True

    # --- changes file rw ---

    def load_changes(self):
        new_changes, version = _read_changes(self.path)
        self._changes = new_changes
        self._baseline = {ch.id: _PersistedFields.from_change(ch) for ch in new_changes}
        self._added_ids.clear()
        self._removed_ids.clear()
        self._list_dirty = False
        self._loaded_version = version
        self.had_external_merge = False

    def _merge_with_disk(self, disk_changes: list[TrackedChange]) -> list[tuple[TrackedChange, _PersistedFields]]:
        local_by_id = {ch.id: ch for ch in self._changes}
        merged: list[tuple[TrackedChange, _PersistedFields]] = []
        seen: set[ChangeIdentifier] = set()

        for disk_ch in disk_changes:
            if disk_ch.id in self._removed_ids:
                continue
            disk_fields = _PersistedFields.from_change(disk_ch)
            if (local_ch := local_by_id.get(disk_ch.id)) is not None:
                base_fields = self._baseline.get(local_ch.id, _EMPTY_FIELDS)
                local_fields = _PersistedFields.from_change(local_ch)
                merged.append((local_ch, _merge_fields(base_fields, local_fields, disk_fields)))
            else:
                merged.append((disk_ch, disk_fields))
            seen.add(disk_ch.id)

        for local_ch in self._changes:
            if local_ch.id in seen or local_ch.id not in self._added_ids:
                continue
            merged.append((local_ch, _PersistedFields.from_change(local_ch)))
            seen.add(local_ch.id)

        return merged

    def save_changes(self) -> bool:
        self.had_external_merge = False
        if not self.has_any_modified_changes():
            return False

        with lock_file(self.path) as target:
            merged_external = False
            if self.is_file_changed():
                disk_changes, _ = _read_changes(target)
                entries = self._merge_with_disk(disk_changes)
                merged_external = True
                _logger.info("merged concurrent changes in %s", target)
            else:
                entries = [(ch, _PersistedFields.from_change(ch)) for ch in self._changes]

            write_json(target, [_serialize_fields(ch, fields) for ch, fields in entries])
            self._loaded_version = _file_version(target.stat())
            self._changes = [ch for ch, _ in entries]
            self._baseline = {ch.id: fields for ch, fields in entries}
            self._added_ids.clear()
            self._removed_ids.clear()
            for ch, fields in entries:
                ch.waiting = fields.waiting
                ch.disabled = fields.disabled
                ch.deleted = fields.deleted
                ch.comments = list(fields.comments)
                ch.modified = False
            self._list_dirty = False
            self.had_external_merge = merged_external
            return True
