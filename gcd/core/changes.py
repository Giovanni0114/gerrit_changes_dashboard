import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from pathlib import Path
from stat import S_IMODE
from tempfile import NamedTemporaryFile

from gcd.core.logs import app_logger
from gcd.core.models import ChangeIdentifier, TrackedChange

_logger = app_logger()


def _file_version(stat: os.stat_result) -> tuple[int, int, int]:
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


@contextmanager
def _lock_file(path: Path) -> Iterator[Path]:
    target = path.resolve()
    # Lock a stable file because replacing the JSON file changes its inode.
    with target.with_name(target.name + ".lock").open("a") as lock:
        flock(lock, LOCK_EX)
        yield target


def _write_json(path: Path, data: list[dict]) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            if path.exists():
                os.fchmod(file.fileno(), S_IMODE(path.stat().st_mode))
            file.write(json.dumps(data, indent=2) + "\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class Changes:
    path: Path
    _changes: list[TrackedChange]

    _loaded_version: tuple[int, int, int]
    _list_dirty: bool
    _index_map: list

    def __init__(self, path: Path) -> None:
        self.path = path
        self._changes = []
        self._index_map = []

        self._list_dirty = False

        if not self.path.exists() or self.path.stat().st_size == 0:
            with _lock_file(self.path) as target:
                if not target.exists() or target.stat().st_size == 0:
                    _write_json(target, [])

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

    def append(self, ch: TrackedChange) -> None:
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
        self._changes = [ch for ch in self._changes if not ch.deleted]
        self._list_dirty = True

    # --- changes file rw ---

    def load_changes(self):
        new_changes = []
        with self.path.open(encoding="utf-8") as file:
            version = _file_version(os.fstat(file.fileno()))
            data = json.load(file)
        if not isinstance(data, list):
            raise ValueError(f"Changes json file {self.path} is not a list")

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
                    comments=entry.get("comments", []),
                )
            )

        self._changes = new_changes
        self._list_dirty = False
        self._loaded_version = version

    def save_changes(self) -> bool:
        if not self.has_any_modified_changes():
            return False

        with _lock_file(self.path) as target:
            if self.is_file_changed():
                # TODO handle this better, maybe  try to merge changes instead of just throwing an error
                raise RuntimeError("Conflict detected: changes file has been modified by another process")

            data = []

            for ch in self._changes:
                change = {
                    "number": ch.number,
                    "instance": ch.instance,
                }

                if ch.waiting:
                    change["waiting"] = ch.waiting

                if ch.disabled:
                    change["disabled"] = ch.disabled

                if ch.deleted:
                    change["deleted"] = ch.deleted

                if ch.comments:
                    change["comments"] = ch.comments

                data.append(change)

            _write_json(target, data)
            self._loaded_version = _file_version(target.stat())
            for ch in self._changes:
                ch.modified = False
            self._list_dirty = False
            return True
