import json
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock

from gcd.core.json_file import lock_file, write_json
from gcd.core.logs import app_logger
from gcd.core.models import ApprovalEntry, TrackedChange

_log = app_logger()


@dataclass
class CacheEntry:
    subject: str | None = None
    project: str | None = None
    owner: dict | None = None
    url: str | None = None
    current_revision: str | None = None
    current_patchset_number: int | None = None
    updated_at: int | None = None
    submitted: bool = False
    abandoned: bool = False
    is_wip: bool = False
    approvals: list[ApprovalEntry] = field(default_factory=list)

    @classmethod
    def from_change(cls, ch: TrackedChange) -> "CacheEntry":
        return cls(
            subject=ch.subject,
            project=ch.project,
            owner=ch.owner.copy() if ch.owner else None,
            url=ch.url,
            current_revision=ch.current_revision,
            current_patchset_number=ch.current_patchset_number,
            updated_at=ch.updated_at,
            submitted=ch.submitted,
            abandoned=ch.abandoned,
            is_wip=ch.is_wip,
            approvals=list(ch.approvals),
        )

    def to_json(self) -> dict:
        return {
            "subject": self.subject,
            "project": self.project,
            "owner": self.owner,
            "url": self.url,
            "current_revision": self.current_revision,
            "current_patchset_number": self.current_patchset_number,
            "updated_at": self.updated_at,
            "submitted": self.submitted,
            "abandoned": self.abandoned,
            "is_wip": self.is_wip,
            "approvals": [
                {"label": a.label, "value": a.value, "by": a.by} | ({"voter_id": a.voter_id} if a.voter_id else {})
                for a in self.approvals
            ],
        }

    @classmethod
    def from_json(cls, data: dict) -> "CacheEntry":
        approvals = [
            ApprovalEntry(
                label=a.get("label", "?"), value=a.get("value", ""), by=a.get("by", ""), voter_id=a.get("voter_id")
            )
            for a in data.get("approvals", [])
            if isinstance(a, dict)
        ]
        raw_updated_at = data.get("updated_at")
        if isinstance(raw_updated_at, bool):
            raise ValueError("updated_at must not be a bool")
        updated_at = int(raw_updated_at) if raw_updated_at is not None else None
        return cls(
            subject=data.get("subject"),
            project=data.get("project"),
            owner=data.get("owner") if isinstance(data.get("owner"), dict) else None,
            url=data.get("url"),
            current_revision=data.get("current_revision"),
            current_patchset_number=(
                int(data["current_patchset_number"]) if data.get("current_patchset_number") is not None else None
            ),
            updated_at=updated_at,
            submitted=bool(data.get("submitted", False)),
            abandoned=bool(data.get("abandoned", False)),
            is_wip=bool(data.get("is_wip", False)),
            approvals=approvals,
        )


def _key(number: int, instance: str) -> str:
    return f"{number}:{instance}"


class SshCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = Lock()
        self._entries = self._read_file(path)
        self._pending: dict[str, CacheEntry | None] = {}
        self._file_mtime: float = self._mtime()

    def _mtime(self) -> float:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return 0.0

    def is_file_changed(self) -> bool:
        return self._mtime() != self._file_mtime

    @staticmethod
    def _read_file(path: Path) -> dict[str, CacheEntry]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            _log.warning("cache load failed, starting empty: %s", exc)
            return {}

        if not isinstance(data, dict):
            _log.warning("cache file %s is not an object, starting empty", path)
            return {}

        loaded: dict[str, CacheEntry] = {}
        for key, value in data.items():
            if not isinstance(value, dict):
                continue
            try:
                loaded[key] = CacheEntry.from_json(value)
            except (TypeError, ValueError) as exc:
                _log.warning("skipping malformed cache entry %s: %s", key, exc)
        return loaded

    @staticmethod
    def clear_file(path: Path) -> None:
        with lock_file(path) as target:
            target.unlink(missing_ok=True)

    def save_file(self) -> bool:
        with self._lock:
            if not self._pending:
                return False
            with lock_file(self.path) as target:
                entries = self._read_file(target)
                for key, entry in self._pending.items():
                    if entry is None:
                        entries.pop(key, None)
                    else:
                        entries[key] = entry
                write_json(target, {key: entry.to_json() for key, entry in entries.items()})
                self._entries = entries
                self._file_mtime = self._mtime()
                self._pending.clear()
            return True

    def get(self, change: TrackedChange) -> CacheEntry | None:
        return self._entries.get(_key(change.number, change.instance))

    def has(self, change: TrackedChange) -> bool:
        return _key(change.number, change.instance) in self._entries

    def cache(self, change: TrackedChange) -> None:
        key = _key(change.number, change.instance)
        entry = CacheEntry.from_change(change)
        with self._lock:
            self._entries[key] = self._pending[key] = entry

    def evict(self, keep: set[tuple[int, str]]) -> int:
        keep_keys = {_key(n, i) for n, i in keep}
        with self._lock:
            removed = self._entries.keys() - keep_keys
            for key in removed:
                del self._entries[key]
                self._pending[key] = None
            return len(removed)

    def hydrate(self, ch: TrackedChange) -> None:
        if (entry := self.get(ch)) is None:
            return

        ch.subject = entry.subject
        ch.project = entry.project
        ch.owner = entry.owner.copy() if entry.owner else None
        ch.url = entry.url
        ch.current_revision = entry.current_revision
        ch.current_patchset_number = entry.current_patchset_number
        ch.updated_at = entry.updated_at
        ch.submitted = entry.submitted
        ch.abandoned = entry.abandoned
        ch.is_wip = entry.is_wip
        ch.approvals = list(entry.approvals)
