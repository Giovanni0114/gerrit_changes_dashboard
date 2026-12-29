from __future__ import annotations

from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from gcd.core.logs import plugin_logger
from gcd.core.utils import get_email_from_git_config

if TYPE_CHECKING:
    from gcd.core import changes, config
    from gcd.core.gerrit import GerritCommunication

CommentRecord = dict[str, object]
CommentQueryResult = list[CommentRecord] | dict[str, str]


@dataclass
class ApprovalEntry:
    label: str
    value: str
    by: str
    voter_id: str | None = field(default=None, compare=False)

    def is_submitted(self) -> bool:
        return self.label.upper() == "SUBM"

    def display_key(self) -> tuple[str, str, str]:
        return str(self.label), str(self.by), str(self.value)

    def voter_key(self) -> tuple[str, str, str]:
        label, name, value = self.display_key()
        return label, self.voter_id or f"name:{name}", value


type ApprovalSnapshot = frozenset[tuple[str, str, str]]


def approval_snapshot(approvals: Iterable[ApprovalEntry]) -> ApprovalSnapshot:
    return frozenset(approval.voter_key() for approval in approvals)


def changed_approval_snapshot(previous: list[ApprovalEntry], current: list[ApprovalEntry]) -> ApprovalSnapshot | None:
    old = approval_snapshot(previous)
    new = approval_snapshot(current)
    if old == new:
        return None

    # Older cache entries store only display names. Match those votes by name
    # after removing votes that already match by account.
    removed_keys = old - new
    added_keys = new - old
    removed = [approval for approval in previous if approval.voter_key() in removed_keys]
    added = [approval for approval in current if approval.voter_key() in added_keys]
    if all(approval.voter_id is None for approval in removed) and Counter(
        approval.display_key() for approval in removed
    ) == Counter(approval.display_key() for approval in added):
        return None
    return new


@dataclass(frozen=True)
class GerritHttpConfig:
    url: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    timeout: float = 10.0
    verify_tls: bool = True


@dataclass(frozen=True)
class GerritInstance:
    name: str
    host: str
    port: int
    email: str | None
    enabled_plugins: frozenset[str] = field(default_factory=frozenset)
    http: GerritHttpConfig | None = None
    ci_mongodb_uri: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.email is None:
            object.__setattr__(self, "email", get_email_from_git_config())


_TRACKED = frozenset(
    {
        "deleted",
        "disabled",
        "waiting",
        "comments",
    }
)
_SENTINEL = object()


@dataclass(frozen=True)
class ChangeIdentifier:
    number: int
    instance: str

    def __repr__(self) -> str:
        return f"{self.number}:{self.instance}"


@dataclass
class TrackedChange:
    number: int
    instance: str

    comments: list[str] = field(default_factory=list)
    approvals: list[ApprovalEntry] = field(default_factory=list)

    deleted: bool = False
    submitted: bool = False
    abandoned: bool = False
    is_wip: bool = False
    disabled: bool = False
    waiting: bool = False

    # --- data from gerrit ---
    subject: str | None = None
    project: str | None = None
    owner: dict | None = None
    url: str | None = None
    current_revision: str | None = None
    current_patchset_number: int | None = None
    updated_at: int | None = None
    error: str | None = None

    modified: bool = field(default=False, init=False)

    @property
    def id(self) -> ChangeIdentifier:
        return ChangeIdentifier(self.number, self.instance)

    def __post_init__(self) -> None:
        object.__setattr__(self, "modified", False)

    def __setattr__(self, name: str, value: object) -> None:
        if name in _TRACKED and getattr(self, name, _SENTINEL) != value:
            super().__setattr__("modified", True)
        super().__setattr__(name, value)

    @property
    def tag_comments(self) -> list[str]:
        return [comment for comment in self.comments if comment.startswith("#") and " " not in comment]

    @property
    def tags(self) -> str | None:
        return " ".join(self.tag_comments) or None

    def __hash__(self) -> int:
        return hash(self.id)

    def is_running(self) -> bool:
        """non-submitted && non-abandoned && non-wip && non-deleted && non-disabled"""
        return not self.submitted and not self.abandoned and not self.is_wip and not self.deleted and not self.disabled

    def is_active(self) -> bool:
        """non-submitted && non-abandoned && non-wip && non-deleted"""
        return not self.submitted and not self.abandoned and not self.is_wip and not self.deleted


@dataclass(frozen=True)
class Index:
    values: frozenset[int]
    wildcard: bool = False
    change_ids: frozenset[ChangeIdentifier] = frozenset()

    def empty(self) -> bool:
        return len(self) == 0

    def single(self) -> bool:
        return len(self) == 1

    def __contains__(self, item: int) -> bool:
        return item in self.values

    def __len__(self) -> int:
        return len(self.change_ids or self.values)

    def __iter__(self) -> Iterator[int]:
        return iter(sorted(self.values))

    def __str__(self) -> str:
        if self.change_ids:
            return f"Index({list(self.change_ids)})"
        return f"Index({sorted(self.values)})"

    def resolve(self, changes_store: changes.Changes) -> list[TrackedChange]:
        if self.change_ids:
            return [ch for ch in changes_store.get_all() if ch.id in self.change_ids]
        resolved = [changes_store.at(idx - 1) for idx in self.values]
        resolved = [ch for ch in resolved if ch is not None]
        return resolved


class Context(dict[str, str]):
    selected_index: Index | None = None


@runtime_checkable
class AppContext(Protocol):
    changes: changes.Changes
    config: config.AppConfig
    gerrit_comm: GerritCommunication
    status_msg: str

    def toggle_waiting(self, rows: Index) -> None: ...
    def toggle_deleted(self, rows: Index) -> None: ...
    def toggle_disabled(self, rows: Index) -> None: ...

    def open_change_webui(self, rows: Index, new_window: bool = False) -> None: ...
    def copy_change_numbers(self, rows: Index) -> None: ...
    def activate(self, rows: Index) -> None: ...
    def review_set_automerge(self, rows: Index) -> None: ...
    def review_abandon(self, rows: Index) -> None: ...
    def review_rebase(self, rows: Index) -> None: ...
    def review_restore(self, rows: Index) -> None: ...
    def review_code_review(self, rows: Index, score: int) -> None: ...
    def review_message(self, rows: Index, message: str) -> None: ...
    def review_submit(self, rows: Index) -> None: ...
    def refresh_all(self) -> None: ...

    def add_change(self, number: int, instance: str) -> None: ...
    def delete_all_submitted(self) -> None: ...
    def purge_deleted(self) -> None: ...
    def restore_all(self) -> None: ...
    def fetch_open_changes(self) -> None: ...
    def open_config_in_editor(self) -> None: ...
    def open_changes_in_editor(self) -> None: ...
    def quit(self) -> None: ...

    # --- Comments ---
    def add_comment(self, rows: Index, text: str) -> None: ...
    def replace_all_comments(self, rows: Index, text: str) -> None: ...
    def edit_last_comment(self, rows: Index, text: str) -> None: ...
    def delete_comment(self, rows: Index, comment_idx: Index) -> None: ...
    def delete_comment_all_tags(self, rows: Index) -> None: ...
    def open_comment_link(self, rows: Index, comment_idx: Index, new_window: bool = False) -> None: ...

    # --- Additional change info ---

    def fetch_comments_from_change(self, ch: TrackedChange) -> CommentQueryResult: ...

    def last_comment(self, row: Index) -> str | None: ...


class BasePlugin(ABC):
    name: str = "base"
    version: str = "0.0.0"
    instance: str

    def __init__(self, ctx: AppContext, instance: str, config: dict):
        self.enabled = True
        self.ctx = ctx
        self.config = config
        self.instance = instance
        self.log = plugin_logger(self.name, self.instance)

        self.log.info(f"plugin initialized for instance={instance} version={self.version}")
        self.log.info(f"config keys=[{', '.join(self.config.keys())}]")

    def metadata(self) -> dict[str, str]:
        return {"name": f"{self.name}:{self.version}"}

    def __repr__(self) -> str:
        return f"{self.name}:{self.version}"

    @abstractmethod
    def on_exit(self) -> None: ...

    @abstractmethod
    def on_init(self) -> None: ...

    @abstractmethod
    def on_activate(self, change_id: ChangeIdentifier, change: TrackedChange) -> None: ...

    def on_new_comment(self, change_id: ChangeIdentifier, new_comment: str) -> None:
        self.log.info("new_comment event handler not implemented")

    def on_new_approval(self, change_id: ChangeIdentifier, new_approval: ApprovalEntry) -> None:
        self.log.info("new_approval event handler not implemented")

    def on_approvals_changed(
        self, change: TrackedChange, source: GerritInstance, revision: str, approvals: ApprovalSnapshot
    ) -> None:
        """Handle a complete approval snapshot if the plugin needs it."""
        return None

    def on_status_changed(self, change_id: ChangeIdentifier, new_status: tuple[str, bool]) -> None:
        self.log.info("status_changed event handler not implemented")

    def on_new_change(self, new_change: TrackedChange) -> None:
        self.log.info("new_change event handler not implemented")


PluginEvent = Literal["new_comment", "new_approval", "approvals_changed", "status_changed", "new_change", "activate"]
