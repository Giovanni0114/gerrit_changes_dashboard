import json
import shlex
import subprocess
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread, current_thread, main_thread
from typing import Literal

from rich.console import Console, Group
from rich.live import Live
from rich.markup import escape
from rich.table import Table

from gcd.core.board_record import board_record
from gcd.core.cache import SshCache
from gcd.core.changes import Changes
from gcd.core.ci_jobs import CiJobCounts, ci_job_counts
from gcd.core.clipboard import copy_text
from gcd.core.config import AppConfig, Layout
from gcd.core.gerrit import GerritCommunication, apply_gerrit_change
from gcd.core.live_board import LiveBoard, LiveBoardError
from gcd.core.logs import app_logger
from gcd.core.models import ChangeIdentifier, CommentQueryResult, GerritInstance, Index, TrackedChange
from gcd.core.plugin_manager import PluginManager
from gcd.core.utils import Arrow, NoEcho
from gcd.tui.display import (
    build_footer,
    build_header,
    build_layout,
    build_table,
    extract_urls,
)
from gcd.tui.input_handler import InputHandler

_console = Console()
_log = app_logger()

EditorTarget = Literal["changes", "config"]


def _merge_identical_values(data: dict[str, list[TrackedChange]]):
    groups = {}

    for key, value in data.items():
        value_key = tuple(value)

        if value_key not in groups:
            groups[value_key] = []

        groups[value_key].append(key)

    result = {}

    for value_key, keys in groups.items():
        merged_key = " ".join(sorted(keys))
        result[merged_key] = list(value_key)

    return result


def _ssh_endpoint(instance: GerritInstance | None) -> tuple[str, str] | None:
    return (instance.host, str(instance.port)) if instance is not None else None


def _store_result(
    ch: TrackedChange,
    data: dict,
    cache: SshCache,
    plugin_manager: PluginManager,
    *,
    source: GerritInstance | None,
) -> None:
    with plugin_manager.ctx.changes.background_update(ch) as accepted:
        if not accepted:
            return
        current = plugin_manager.ctx.config.get_instance_by_name(ch.instance)
        if _ssh_endpoint(source) != _ssh_endpoint(current):
            return
        if "error" in data:
            ch.error = data["error"]
            return

        ch.error = None
        old_approvals = ch.approvals
        was_submitted = ch.submitted
        apply_gerrit_change(ch, data)
        approvals = ch.approvals
        submitted = ch.submitted
        stopped_waiting = ch.waiting and approvals != old_approvals
        if stopped_waiting:
            ch.waiting = False

        cache.cache(ch)

    # Plugins may perform I/O; do not keep a paint waiting for them.
    for approval in approvals:
        if approval not in old_approvals:
            plugin_manager.emit("new_approval", ch.instance, ch.id, approval)

    if stopped_waiting:
        plugin_manager.emit("status_changed", ch.instance, ch.id, ("waiting", False))

    if submitted != was_submitted:
        plugin_manager.emit("status_changed", ch.instance, ch.id, ("submitted", submitted))


class App:
    # Config/changes files are polled at most this often, independently of the
    # UI render tick, to keep idle CPU low (see reload_config).
    CONFIG_POLL_INTERVAL_SEC: float = 5.0

    def __init__(self, config: AppConfig, *, live_board: LiveBoard | None = None) -> None:
        self.config = config
        self.changes = Changes(live_board.changes_path if live_board is not None else config.changes_path)
        self.cache = SshCache(self.config.cache_path)
        self._remapped_instances: set[str] = set()
        self.gerrit_comm = GerritCommunication(on_request_start=self._on_ssh_request_start)
        self.plugin_manager = PluginManager(self)

        self.status_msg: str = ""
        self.exit_msg: str = ""
        self.running: bool = True
        self.key_queue: Queue[str | Arrow] = Queue()
        self.input: InputHandler = InputHandler(self)
        self.refresh_done = Event()
        self.refresh_done.set()
        self.refresh_pending: bool = False
        self._refresh_lock = self.changes.state_lock
        self._ci_counts: dict[tuple[GerritInstance, int, int], CiJobCounts] = {}
        self.seconds_since_refresh: float = 0.0
        self.seconds_since_config_poll: float = 0.0
        self.pending_editor: EditorTarget | None = None
        self._pause_keys = Event()

        self.needs_visual_update = False
        self._last_console_size = _console.size
        self._last_ssh_busy = False
        self._live: Live | None = None
        self._live_board = live_board
        self._pending_live_rows: tuple[bytes, ...] | None = None

        self._sync_cache_with_changes()

        _log.info(
            "app init config=%s instances=%d tracked=%d plugins=%d",
            self.config.path,
            len(self.config.instances),
            self.changes.count(),
            len(self.plugin_manager.plugins_per_instance),
        )

        _log.info(f"app plugins: {self.plugin_manager.plugins_per_instance}")

    def _sync_cache_with_changes(
        self, previous: tuple[TrackedChange, ...] = (), remapped: frozenset[str] = frozenset()
    ) -> None:
        """Hydrate tracked changes from the cache, which may serve other boards."""
        existing = {id(ch): ch for ch in previous}
        if remapped:
            self._remapped_instances.update(remapped)
            # A detached row can still return to the board carrying a plugin's edit.
            affected = existing | {id(ch): ch for ch in self.changes.retained_changes()}
            for ch in affected.values():
                if ch.instance in remapped:
                    apply_gerrit_change(ch, {})
                    ch.error = None

        # A later poll can introduce new rows, but the shared cache still has no endpoint provenance.
        for ch in self.changes.get_all():
            if id(ch) not in existing and ch.instance not in self._remapped_instances:
                self.cache.hydrate(ch)

    def _resolve_index(self, rows: Index) -> list[TrackedChange]:
        changes = self.changes.get_running() if rows.wildcard else rows.resolve(self.changes)
        if not changes:
            self.status_msg = "[red]No matching changes for operation[/red]"

        return changes

    def _resolve_index_for_all(self, rows: Index) -> list[TrackedChange]:
        changes = self.changes.get_all() if rows.wildcard else rows.resolve(self.changes)
        if not changes:
            self.status_msg = "[red]No matching changes for operation[/red]"

        return changes

    # --- Query methods ---

    def _query_group(
        self, instance: GerritInstance, group: list[TrackedChange]
    ) -> tuple[GerritInstance, list[TrackedChange], dict[str, dict]]:
        results = self.gerrit_comm.query_changes(instance, [str(ch.number) for ch in group])
        return instance, group, results

    def _do_query(self, changes: list[TrackedChange]) -> None:
        if not changes:
            return

        grouped: dict[GerritInstance, list[TrackedChange]] = {}
        unknown: list[TrackedChange] = []
        with self._refresh_lock:
            for ch in changes:
                instance = self.config.get_instance_by_name(ch.instance)
                if instance is None:
                    unknown.append(ch)
                else:
                    grouped.setdefault(instance, []).append(ch)

        for ch in unknown:
            _log.warning("query skipped: unknown instance %r for change %s", ch.instance, ch.number)
            _store_result(
                ch, {"error": f'unknown instance "{ch.instance}"'}, self.cache, self.plugin_manager, source=None
            )

        if not grouped:
            return

        with ThreadPoolExecutor(max_workers=len(grouped) or 1) as pool:
            futures = [pool.submit(self._query_group, instance, group) for instance, group in grouped.items()]
            for future in futures:
                instance, group, results = future.result()
                for ch in group:
                    data = results.get(str(ch.number), {"error": "Change not found"})
                    _store_result(ch, data, self.cache, self.plugin_manager, source=instance)

    def query_active_changes(self) -> None:
        self._do_query(self.changes.get_running())

    def query_disabled_once(self) -> None:
        uncached = [ch for ch in self.changes.get_disabled() if not self.cache.has(ch)]
        self._do_query(uncached)

    # --- Review methods ---

    def review_set_automerge(self, rows: Index) -> None:
        for ch in self._resolve_index(rows):
            self._review_set_automerge(ch)

    def _review_set_automerge(self, ch: TrackedChange) -> None:
        if ch.current_revision is None:
            self.status_msg = f"[red]cannot set automerge for change {ch.number} - no current revision known[/red]"
            return

        if ch.submitted:
            self.status_msg = (
                f"[yellow]cannot set automerge for change {ch.number} - change is already submitted[/yellow]"
            )
            return

        if any(approval.label == "Automerge" for approval in ch.approvals):
            self.status_msg = f"[yellow]Label Automerge already exists for change {ch.number}[/yellow]"
            return

        instance = self.config.get_instance_by_name(ch.instance)
        if instance is None:
            self.status_msg = f"[red]cannot find instance '{ch.instance}' for change #{ch.number}[/red]"
            return

        result = self.gerrit_comm.review_set_automerge(instance, ch.current_revision)

        if "error" in result:
            self.status_msg = f"[red]Automerge failed for change #{ch.number}: {result['error']}[/red]"
            _log.warning("automerge failed change=%s instance=%s error=%s", ch.number, ch.instance, result["error"])
        else:
            self.status_msg = f"[green]Automerge +1 set for change #{ch.number}[/green]"
            _log.info("automerge set change=%s instance=%s", ch.number, ch.instance)
            self._start_refresh()

    def review_code_review(self, rows: Index, score: int) -> None:
        for ch in self._resolve_index(rows):
            self._review_code_review(ch, score)

    def _review_code_review(self, ch: TrackedChange, score: int) -> None:
        if score < -2 or score > 2:
            self.status_msg = f"[red]Score out of range: {score}[/red]"
            return

        if ch.current_revision is None:
            self.status_msg = f"[red]cannot set code-review for change {ch.number} - no current revision known[/red]"
            return

        instance = self.config.get_instance_by_name(ch.instance)
        if instance is None:
            self.status_msg = f"[red]cannot find instance '{ch.instance}' for change {ch.number}[/red]"
            return

        result = self.gerrit_comm.review_code_review(instance, ch.current_revision, score)

        if "error" in result:
            self.status_msg = f"[red]Code-Review failed for change #{ch.number}: {result['error']}[/red]"
            _log.warning(
                "code-review failed change=%s instance=%s score=%d error=%s",
                ch.number,
                ch.instance,
                score,
                result["error"],
            )
        else:
            sign = "+" if score > 0 else ""
            self.status_msg = f"[green]Code-Review {sign}{score} set for change #{ch.number}[/green]"
            _log.info("code-review set change=%s instance=%s score=%d", ch.number, ch.instance, score)
            self._start_refresh()

    def review_message(self, rows: Index, message: str) -> None:
        if not message.strip():
            self.status_msg = "[red]Cannot publish an empty message[/red]"
            _log.warning("review message skipped: empty message")
            return

        changes = self._resolve_index(rows)
        if not changes:
            return

        published = 0
        failures: list[str] = []

        for ch in changes:
            if ch.current_revision is None:
                failures.append(f"#{ch.number}: no current revision known")
                _log.warning("review message skipped change=%s: no current revision", ch.number)
                continue

            instance = self.config.get_instance_by_name(ch.instance)
            if instance is None:
                failures.append(f"#{ch.number}: unknown instance '{ch.instance}'")
                _log.warning("review message skipped change=%s: unknown instance=%s", ch.number, ch.instance)
                continue

            result = self.gerrit_comm.review_message(instance, ch.current_revision, message)
            if "error" in result:
                failures.append(f"#{ch.number}: {result['error']}")
                _log.warning(
                    "review message failed change=%s instance=%s error=%s",
                    ch.number,
                    ch.instance,
                    result["error"],
                )
                continue

            published += 1
            _log.info("review message published change=%s instance=%s", ch.number, ch.instance)

        if failures:
            color = "yellow" if published else "red"
            details = "; ".join(failures)
            self.status_msg = (
                f"[{color}]Message published to {published} of {len(changes)} changes; failed: {details}[/{color}]"
            )
            return

        noun = "change" if published == 1 else "changes"
        self.status_msg = f"[green]Message published to {published} {noun}[/green]"

    def review_abandon(self, rows: Index) -> None:
        for ch in self._resolve_index(rows):
            self._review_abandon(ch)

    def _review_abandon(self, ch: TrackedChange) -> None:
        if ch.current_revision is None:
            self.status_msg = f"[red]cannot abandon change {ch.number} - no current revision known[/red]"
            return

        instance = self.config.get_instance_by_name(ch.instance)
        if instance is None:
            self.status_msg = f"[red]cannot find instance '{ch.instance}' for change {ch.number}[/red]"
            return

        result = self.gerrit_comm.review_abandon(instance, ch.current_revision)

        if "error" in result:
            self.status_msg = f"[red]Abandon failed for change {ch.number}: {result['error']}[/red]"
            _log.warning("abandon failed change=%s instance=%s error=%s", ch.number, ch.instance, result["error"])
        else:
            self.status_msg = f"[green]Change {ch.number} abandoned[/green]"
            _log.info("change abandoned change=%s instance=%s", ch.number, ch.instance)
            self._start_refresh()

    def review_restore(self, rows: Index) -> None:
        for ch in self._resolve_index(rows):
            self._review_restore(ch)

    def _review_restore(self, ch: TrackedChange) -> None:
        if ch.current_revision is None:
            self.status_msg = f"[red]cannot restore change {ch.number} - no current revision known[/red]"
            return

        instance = self.config.get_instance_by_name(ch.instance)
        if instance is None:
            self.status_msg = f"[red]cannot find instance '{ch.instance}' for change {ch.number}[/red]"
            return

        result = self.gerrit_comm.review_restore(instance, ch.current_revision)

        if "error" in result:
            self.status_msg = f"[red]Restore failed for change {ch.number}: {result['error']}[/red]"
            _log.warning("restore failed change=%s instance=%s error=%s", ch.number, ch.instance, result["error"])
        else:
            self.status_msg = f"[green]Change {ch.number} restored[/green]"
            _log.info("change restored change=%s instance=%s", ch.number, ch.instance)
            self._start_refresh()

    def review_submit(self, rows: Index) -> None:
        for ch in self._resolve_index(rows):
            self._review_submit(ch)

    def _review_submit(self, ch: TrackedChange) -> None:
        if ch.current_revision is None:
            self.status_msg = f"[red]cannot submit change {ch.number} - no current revision known[/red]"
            return

        instance = self.config.get_instance_by_name(ch.instance)
        if instance is None:
            self.status_msg = f"[red]cannot find instance '{ch.instance}' for change {ch.number}[/red]"
            return

        result = self.gerrit_comm.review_submit(instance, ch.current_revision)

        if "error" in result:
            self.status_msg = f"[red]Submit failed for change {ch.number}: {result['error']}[/red]"
            _log.warning("submit failed change=%s instance=%s error=%s", ch.number, ch.instance, result["error"])
        else:
            self.status_msg = f"[green]Change {ch.number} submitted[/green]"
            _log.info("change submitted change=%s instance=%s", ch.number, ch.instance)
            self._start_refresh()

    def review_rebase(self, rows: Index) -> None:
        for ch in self._resolve_index(rows):
            self._review_rebase(ch)

    def _review_rebase(self, ch: TrackedChange) -> None:
        if ch.current_revision is None:
            self.status_msg = f"[red]cannot rebase change {ch.number} - no current revision known[/red]"
            return

        instance = self.config.get_instance_by_name(ch.instance)
        if instance is None:
            self.status_msg = f"[red]cannot find instance '{ch.instance}' for change {ch.number}[/red]"
            return

        result = self.gerrit_comm.review_rebase(instance, ch.current_revision)

        if "error" in result:
            self.status_msg = f"[red]Rebase failed for change {ch.number}: {result['error']}[/red]"
            _log.warning("rebase failed change=%s instance=%s error=%s", ch.number, ch.instance, result["error"])
        else:
            self.status_msg = f"[green]Rebase triggered for change {ch.number}[/green]"
            _log.info("rebase triggered change=%s instance=%s", ch.number, ch.instance)
            self._start_refresh()

    # --- gerrit fetch additional info ---

    def fetch_comments_from_change(self, ch: TrackedChange) -> CommentQueryResult:
        instance = self.config.get_instance_by_name(ch.instance)
        if instance is None:
            self.status_msg = f"[red]cannot find instance '{ch.instance}' for change {ch.number}[/red]"
            return {"error": "Instance not found"}

        return self.gerrit_comm.query_change_comments(instance, str(ch.number))

    # def _review_rebase(self, ch: TrackedChange) -> None:

    # --- Open WebUI ---

    def open_change_webui(self, rows: Index, new_window: bool = False) -> None:
        changes = self._resolve_index(rows)
        if new_window and changes:
            self._open_change_webui(changes[0], True)
            changes = changes[1:]

        for ch in changes:
            self._open_change_webui(ch)

    def _open_change_webui(self, ch: TrackedChange, new_window: bool = False) -> None:
        if ch.url:
            webbrowser.open(ch.url, 1 if new_window else 0)
        else:
            self.status_msg = f"[red]URL not found for change {ch.number}[/red]"

    def copy_change_numbers(self, rows: Index) -> None:
        changes = self._resolve_index_for_all(rows)
        if not changes:
            return

        change_ids = {change.id for change in changes}
        numbers = sorted(change_id.number for change_id in change_ids)
        try:
            copy_text(" ".join(str(number) for number in numbers))
        except RuntimeError as exc:
            self.status_msg = f"[red]Could not copy to clipboard: {escape(str(exc))}[/red]"
        else:
            self.status_msg = "[green]Copied to clipboard[/green]"

    def activate(self, rows: Index) -> None:
        for ch in self._resolve_index_for_all(rows):
            self.plugin_manager.emit("activate", ch.instance, ch.id, ch)

    # --- Editor methods ---

    def open_config_in_editor(self) -> None:
        self.pending_editor = "config"

    def open_changes_in_editor(self) -> None:
        self.pending_editor = "changes"

    def _run_editor(self, target: EditorTarget) -> None:
        editor_cmd = self.config.editor

        if not editor_cmd:
            self.status_msg = "[red]No editor configured. Set EDITOR env var or 'editor' in config.[/red]"
            return

        _targets: dict[EditorTarget, Path] = {
            "config": self.config.path,
            "changes": self.changes.path,
        }

        path = _targets.get(target)

        if not path:
            raise ValueError(f"Unknown editor target {target}")

        # Pause the key reader thread so it doesn't compete with the editor for stdin
        self._pause_keys.set()
        # Give the key reader time to finish any in-flight read_key() call (timeout=0.1s)
        time.sleep(0.15)

        no_echo = NoEcho.instance
        if no_echo is not None:
            no_echo.disable()

        try:
            cmd = [*shlex.split(editor_cmd), str(path)]
            subprocess.run(cmd, check=False)
        except (FileNotFoundError, OSError) as exc:
            self.status_msg = f"[red]Failed to open editor '{editor_cmd}': {exc}[/red]"
        finally:
            if no_echo is not None:
                # Re-apply cbreak mode for key reading
                no_echo.enable()
            # Drain any stale keys that accumulated during the editor session
            while True:
                try:
                    self.key_queue.get_nowait()
                except Empty:
                    break
            self._pause_keys.clear()

    # --- Display methods ---

    def make_tables(self) -> tuple[list[Table], list[ChangeIdentifier]]:
        tables, rows, _, _ = self._make_tables_with_rows()
        return tables, [ch.id for ch in rows]

    def _make_tables_with_rows(self) -> tuple[list[Table], list[TrackedChange], list[CiJobCounts | None], AppConfig]:
        # Take the grouping and row data at the same point in the refresh.
        # Copy comments too, since background plugins may append to them.
        with self._refresh_lock:
            sections = [
                (title, [replace(ch, comments=ch.comments.copy()) for ch in changes])
                for title, changes in self._table_sections()
            ]
            ci_counts = self._ci_counts
            config = self.config

        ci_instances = {instance.name: instance for instance in config.instances if instance.ci_mongodb_uri}
        selected_rows = self.input.selected_rows()
        selected_changes = self.input.selected_change_ids()
        cursor_row = self.input.cursor
        tables = []
        rows = []
        row_counts = []
        for title, changes in sections:
            section_counts = None
            if ci_instances:
                section_counts = {
                    ch.id: count
                    for ch in changes
                    if not (ch.error or ch.disabled or ch.deleted)
                    and (instance := ci_instances.get(ch.instance)) is not None
                    and (patchset := ch.current_patchset_number) is not None
                    and (count := ci_counts.get((instance, ch.number, patchset))) is not None
                }
            tables.append(
                build_table(
                    changes,
                    selected_rows,
                    header_text=title,
                    index_start_at=len(rows) + 1,
                    cursor_row=cursor_row,
                    selected_changes=selected_changes,
                    ci_counts=section_counts,
                )
            )
            rows.extend(changes)
            row_counts.extend((section_counts or {}).get(ch.id) for ch in changes)
        return tables, rows, row_counts, config

    def _table_sections(self) -> list[tuple[str | None, list[TrackedChange]]]:
        changes = self.changes.get_all()
        match self.config.layout:
            case Layout.DEFAULT:
                return [(None, changes)]
            case Layout.INSTANCES:
                return [
                    (instance.name, group)
                    for instance in self.config.instances
                    if (group := [ch for ch in changes if ch.instance == instance.name])
                ]
            case Layout.TAGS:
                tags = self.changes.get_all_per_tag()
                return [
                    (tag, tags[tag])
                    for tag in sorted(tags)
                    if tags[tag] and not any(value in self.config.hide_tags for value in tag.split())
                ]
            case Layout.PROJECTS:
                projects = self.changes.get_all_per_project()
                ordered_projects = sorted(projects, key=lambda project: project or "")
                return [(project, projects[project]) for project in ordered_projects if projects[project]]
        return []

    def build(self, prompt_msg: str | None = None) -> Group:
        """Build the display layout (header, optional prompt, table with hints in caption)."""
        header = build_header()

        tables, rows, row_counts, config = self._make_tables_with_rows()

        footer = build_footer(
            config,
            self.status_msg,
            self.input.hints(),
            ssh_requests=self.gerrit_comm.ssh_request_count,
            busy=self.gerrit_comm.ssh_busy,
        )

        self.changes.set_map([ch.id for ch in rows])
        if self._live_board is not None:
            endpoints = {instance.name: _ssh_endpoint(instance) for instance in config.instances}
            self._pending_live_rows = tuple(
                json.dumps(
                    {**board_record(ch, error=ch.error, ci_counts=count), "ssh_endpoint": endpoints.get(ch.instance)}
                ).encode()
                for ch, count in zip(rows, row_counts, strict=True)
            )

        if prompt_msg is None:
            prompt_msg = self.input.prompt()
        return build_layout(header, tables, footer, prompt=prompt_msg, show_header=config.show_header or False)

    def visual_update_if_needed(self, live: Live) -> None:
        if self.needs_visual_update:
            self._paint(live)
            self.needs_visual_update = False

    def _paint(self, live: Live) -> None:
        # auto_refresh is disabled on the Live, so force the paint ourselves.
        live.update(self.build(), refresh=True)
        self._publish_live_rows(live)

    def _publish_live_rows(self, live: Live) -> None:
        if self._live_board is not None:
            displayed = live.console.is_terminal and not live.console.is_dumb_terminal
            self._live_board.publish(self._pending_live_rows if displayed else None)

    def _check_terminal_resize(self) -> None:
        """Flag a repaint on terminal resize.

        The Live auto-refresh thread used to cover resizes implicitly; with it
        disabled we poll the console size (a cheap ioctl) and repaint only when
        the dimensions actually change.
        """
        size = _console.size
        if size != self._last_console_size:
            self._last_console_size = size
            self.needs_visual_update = True

    def _check_ssh_activity(self) -> None:
        """Flag a repaint when Gerrit SSH activity starts or stops (footer dot)."""
        busy = self.gerrit_comm.ssh_busy
        if busy != self._last_ssh_busy:
            self._last_ssh_busy = busy
            self.needs_visual_update = True

    def _on_ssh_request_start(self) -> None:
        """Paint the busy dot before a blocking SSH call freezes the main loop.

        Background threads are skipped; the main loop picks their activity up
        via _check_ssh_activity.
        """
        if self._live is None or current_thread() is not main_thread():
            return
        self._paint(self._live)

    # --- AppContext interface (called by InputHandler) ---

    def toggle_waiting(self, rows: Index) -> None:
        if rows.wildcard:
            self.toggle_all_waiting()

        for ch in rows.resolve(self.changes):
            with self._refresh_lock:
                waiting = not ch.waiting
                ch.waiting = waiting
            self.plugin_manager.emit("status_changed", ch.instance, ch.id, ("waiting", waiting))

    def toggle_all_waiting(self) -> None:
        if not (candidates := self.changes.get_active()):
            self.status_msg = "[dim]No active changes to toggle[/dim]"
            return

        with self._refresh_lock:
            target = not all(ch.waiting for ch in candidates)
        for ch in candidates:
            with self._refresh_lock:
                if ch.waiting == target:
                    continue
                ch.waiting = target
            self.plugin_manager.emit("status_changed", ch.instance, ch.id, ("waiting", target))

    def toggle_deleted(self, rows: Index) -> None:
        if rows.wildcard:
            self.toggle_all_deleted()

        for ch in rows.resolve(self.changes):
            ch.deleted = not ch.deleted
            self.plugin_manager.emit("status_changed", ch.instance, ch.id, ("deleted", ch.deleted))

    def toggle_all_deleted(self) -> None:
        if not (candidates := self.changes.get_all()):
            self.status_msg = "[dim]No active changes to toggle[/dim]"
            return

        target = not all(ch.deleted for ch in candidates)
        for ch in candidates:
            if ch.deleted == target:
                continue
            ch.deleted = target
            self.plugin_manager.emit("status_changed", ch.instance, ch.id, ("deleted", target))

    def toggle_disabled(self, rows: Index) -> None:
        if rows.wildcard:
            self.toggle_all_disabled()

        for ch in rows.resolve(self.changes):
            ch.disabled = not ch.disabled
            self.plugin_manager.emit("status_changed", ch.instance, ch.id, ("disabled", ch.disabled))

    def toggle_all_disabled(self) -> None:
        candidates = self.changes.get_active()
        if not candidates:
            self.status_msg = "[dim]No active changes to toggle[/dim]"
            return

        target = not all(ch.disabled for ch in candidates)
        for ch in candidates:
            if ch.disabled == target:
                continue
            ch.disabled = target
            self.plugin_manager.emit("status_changed", ch.instance, ch.id, ("disabled", target))

    def refresh_all(self) -> None:
        # I know this is not a obvious place for cleaning status msg but I want to have easy way for it
        # TODO: will have to create a more sophisticated way of hadling the status msg
        # something like:
        # self.status.append(StatusLevel.INFO, "Something happened")
        # self.status.append(StatusLevel.WARN, "You did something wrong")
        # self.status.append(StatusLevel.ERROR, "")
        self.status_msg = ""

        self._start_refresh()

    def add_change(self, number: int, instance: str) -> None:
        new_change = TrackedChange(number=number, instance=instance)
        self.changes.append(new_change)
        self.plugin_manager.emit("new_change", new_change.instance, new_change)
        self.status_msg = f"[green]Added {number} @ {instance}[/green]"
        _log.info("change added number=%d instance=%s", number, instance)

    def delete_all_submitted(self) -> None:
        count = 0
        for ch in self.changes.get_submitted():
            if not ch.deleted:
                count += 1
                ch.deleted = True
                self.plugin_manager.emit("status_changed", ch.instance, ch.id, ("deleted", True))

        if count > 0:
            self.status_msg = f"[red]{count} submitted change(s) marked for deletion[/red]"
        else:
            self.status_msg = "[dim]No submitted changes to delete[/dim]"

    def purge_deleted(self) -> None:
        count_before = self.changes.count()
        self.changes.remove_all_deleted()
        removed = count_before - self.changes.count()

        if removed > 0:
            self.status_msg = f"[red]Purge requested for {removed} change(s)[/red]"
        else:
            self.status_msg = "[dim]Nothing to purge[/dim]"

    def restore_all(self) -> None:
        count = 0
        for ch in self.changes.get_deleted():
            if ch.deleted:
                count += 1
                ch.deleted = False
                self.plugin_manager.emit("status_changed", ch.instance, ch.id, ("deleted", False))

        if count > 0:
            self.status_msg = f"[green]{count} change(s) restored[/green]"
        else:
            self.status_msg = "[dim]Nothing to restore[/dim]"

    def _fetch_open_changes_from_instance(self, instance: GerritInstance) -> int:
        if not instance.email:
            self.status_msg = f"[red]Insufficient configuration for auto-fetching for instance: {instance}[/red]"
            return 0

        results = self.gerrit_comm.query_open_changes(instance)

        added = 0
        tracked = {ch.id for ch in self.changes.get_all()}

        for change_data in results:
            if change_data.get("wip"):
                continue

            number = change_data.get("number")

            if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
                continue

            change_id = ChangeIdentifier(number, instance.name)
            if change_id in tracked:
                continue

            ch = TrackedChange(number=number, instance=instance.name)
            self.changes.append(ch)
            _store_result(ch, change_data, self.cache, self.plugin_manager, source=instance)
            self.plugin_manager.emit("new_change", ch.instance, ch)
            tracked.add(change_id)
            added += 1

        return added

    def fetch_open_changes(self) -> None:
        added = 0

        for instance in self.config.instances:
            added += self._fetch_open_changes_from_instance(instance)

        _log.info("fetch_open_changes added=%d instances=%d", added, len(self.config.instances))

        if added:
            self.status_msg = f"[green]Added {added} change(s)[/green]"
            self._start_refresh()
        else:
            self.status_msg = f"[dim] No new changes on {len(self.config.instances)} instances[/dim]"

    def quit(self) -> None:
        self.changes.remove_all_deleted()
        _log.info("app quit")
        self.running = False

    # --- Comments ---

    def add_comment(self, rows: Index, text: str) -> None:
        for ch in self._resolve_index_for_all(rows):
            self._add_comment(ch, text)

            self.plugin_manager.emit("new_comment", ch.instance, ch.id, text)

    def _add_comment(self, ch: TrackedChange, text: str) -> None:
        with self._refresh_lock:
            ch.comments = [*ch.comments, text]

    def replace_all_comments(self, rows: Index, text: str) -> None:
        for ch in self._resolve_index_for_all(rows):
            self._replace_all_comments(ch, text)

            self.plugin_manager.emit("new_comment", ch.instance, ch.id, text)

    def _replace_all_comments(self, ch: TrackedChange, text: str) -> None:
        with self._refresh_lock:
            ch.comments = [text]

    def edit_last_comment(self, rows: Index, text: str) -> None:
        for ch in self._resolve_index_for_all(rows):
            self._edit_last_comment(ch, text)

            self.plugin_manager.emit("new_comment", ch.instance, ch.id, text)

    def _edit_last_comment(self, ch: TrackedChange, text: str) -> None:
        with self._refresh_lock:
            if ch.comments:
                new = list(ch.comments)
                new[-1] = text
                ch.comments = new

    def delete_comment(self, rows: Index, comment_idx: Index) -> None:
        for ch in self._resolve_index_for_all(rows):
            self._delete_comment(ch, comment_idx)

    def _delete_comment(self, ch: TrackedChange, comment_idx: Index) -> None:
        with self._refresh_lock:
            if comment_idx.wildcard:
                ch.comments = [com for com in ch.comments if com.startswith("#")]
                return

            new = list(ch.comments)
            for idx in sorted([i - 1 for i in comment_idx.values], reverse=True):
                if 0 <= idx < len(new):
                    new.pop(idx)
            ch.comments = new

    def delete_comment_all_tags(self, rows: Index) -> None:
        for ch in self._resolve_index_for_all(rows):
            self._delete_comment_all_tags(ch)

    def _delete_comment_all_tags(self, ch: TrackedChange) -> None:
        with self._refresh_lock:
            ch.comments = [com for com in ch.comments if not com.startswith("#")]

    def last_comment(self, row: Index) -> str | None:
        """Return the last comment of the single change addressed by ``row``, or None."""
        changes = row.resolve(self.changes)
        if not changes or not changes[0].comments:
            return None
        return changes[0].comments[-1]

    def open_comment_link(self, rows: Index, comment_idx: Index, new_window: bool = False) -> None:
        for ch in self._resolve_index_for_all(rows):
            comments = ch.comments
            if comment_idx.wildcard:
                targets = comments
            else:
                targets = [comments[ci - 1] for ci in comment_idx if 0 < ci <= len(comments)]
            for url in extract_urls("\n".join(targets)):
                webbrowser.open(url, 1 if new_window else 0)
                new_window = False

    # --- Threading ---

    def _key_reader(self) -> None:
        """Background thread: reads keys from stdin and puts them in the queue."""

        no_echo = NoEcho.instance
        if no_echo is None:
            return
        while True:
            if self._pause_keys.is_set():
                time.sleep(0.05)
                continue
            k = no_echo.read_key(timeout=0.1)
            if k is not None:
                self.key_queue.put(k)

    def _refresh_ci_counts(self) -> None:
        instances = [instance for instance in self.config.instances if instance.ci_mongodb_uri]
        if not instances:
            with self._refresh_lock:
                self._ci_counts = {}
            return
        with self._refresh_lock:
            patchsets: dict[str, dict[int, int]] = {instance.name: {} for instance in instances}
            for ch in self.changes.get_all():
                if ch.instance not in patchsets or ch.error or ch.disabled or ch.deleted:
                    continue
                if ch.current_patchset_number is not None:
                    patchsets[ch.instance][ch.number] = ch.current_patchset_number

        counts = {}
        for instance in instances:
            current = patchsets[instance.name]
            for number, count in ci_job_counts(instance, current).items():
                counts[instance, number, current[number]] = count

        with self._refresh_lock:
            self._ci_counts = counts

    def _bg_refresh(self, *, refresh_gerrit: bool = True, include_disabled: bool = False) -> None:
        """Refresh Gerrit and CI in the background, then signal completion."""
        try:
            if refresh_gerrit:
                self.query_active_changes()
                if include_disabled:
                    self.query_disabled_once()
            self._refresh_ci_counts()
        finally:
            self.refresh_done.set()

    def _start_refresh(self, *, refresh_gerrit: bool = True, include_disabled: bool = False) -> None:
        """Kick off a background refresh if one isn't running."""
        if self.refresh_done.is_set():
            self.refresh_done.clear()
            self.refresh_pending = True
            self.seconds_since_refresh = 0.0
            Thread(
                target=self._bg_refresh,
                kwargs={"refresh_gerrit": refresh_gerrit, "include_disabled": include_disabled},
                daemon=True,
            ).start()

    # --- Config methods ---

    def _poll_config_if_due(self, elapsed: float) -> bool:
        """Reload config at most once per CONFIG_POLL_INTERVAL_SEC.

        Accumulates ``elapsed`` seconds and, once the interval is reached, runs
        reload_config and resets the accumulator. Returns True only when a reload
        actually reported changes. Keeps file polling and its save calls off the
        high-frequency render tick.
        """
        self.seconds_since_config_poll += elapsed
        if self.seconds_since_config_poll < self.CONFIG_POLL_INTERVAL_SEC:
            return False
        self.seconds_since_config_poll = 0.0
        return self.reload_config()

    def reload_config(self, force: bool = False) -> bool:
        """Check both files for changes and reload if needed. Returns True if either was reloaded."""
        try:
            self.cache.save_file()
            with self._refresh_lock:
                previous_changes = self.changes.retained_changes()
            changes_changed = self.changes.refresh_changes()
        except Exception as exc:
            self.status_msg = f"[red]Config error: {escape(str(exc))}[/red]"
            _log.error("config reload failed: %s", exc)
            return False

        if not force and not self.config.is_file_changed() and not changes_changed:
            return False
        try:
            config = AppConfig(self.config.path)
            with self._refresh_lock:
                previous = {instance.name: _ssh_endpoint(instance) for instance in self.config.instances}
                current = {instance.name: _ssh_endpoint(instance) for instance in config.instances}
                remapped = frozenset(
                    name for name in previous.keys() | current.keys() if previous.get(name) != current.get(name)
                )
                self._sync_cache_with_changes(previous_changes, remapped)
                self.config = config

            self.status_msg = "[green]Config reloaded[/green]"
            _log.info(
                "config reloaded config=%s instances=%d tracked=%d",
                self.config.path,
                len(self.config.instances),
                self.changes.count(),
            )
            return True
        except Exception as exc:
            self.status_msg = f"[red]Config error: {exc}[/red]"
            _log.error("config reload failed: %s", exc)
            return False

    # --- Main loop ---

    def run(self) -> None:
        """Initialize plugins, start background refresh and threads, enter main loop."""
        self.plugin_manager.init()
        self._start_refresh(include_disabled=True)

        reader_thread = Thread(target=self._key_reader, daemon=True)
        reader_thread.start()

        try:
            with (
                Live(self.build(), console=_console, auto_refresh=False, screen=True) as live,
                ExitStack() as display,
            ):
                if self._live_board is not None:
                    display.callback(self._live_board.publish, None)
                self._publish_live_rows(live)
                self._live = live
                while self.running:
                    time.sleep(self.config.ui_refresh_interval_sec)
                    self.seconds_since_refresh += self.config.ui_refresh_interval_sec

                    # Check if background refresh just completed
                    if self.refresh_pending and self.refresh_done.is_set():
                        self.refresh_pending = False
                        self.needs_visual_update = True

                    self._check_pending_input()

                    if not self.running:
                        return

                    self._check_pending_editor(live)

                    self._check_terminal_resize()
                    self._check_ssh_activity()

                    if self._poll_config_if_due(self.config.ui_refresh_interval_sec):
                        self._start_refresh()
                        self.needs_visual_update = True
                    elif self.seconds_since_refresh >= self.config.interval:
                        self.status_msg = ""
                        self._start_refresh()
                        self.needs_visual_update = True

                    self.visual_update_if_needed(live)

        except KeyboardInterrupt:
            pass
        finally:
            self._live = None
            try:
                self.changes.save_changes_on_exit()
            except Exception as exc:
                self.exit_msg = f"Failed to save changes: {exc}."
                _log.error("final save failed: %s", exc)
            self.plugin_manager.shutdown()
            _console.print(f"\n[dim]Stopped. {self.exit_msg} {self.changes.count()} change(s) saved. Bye![/dim]")

    def _check_pending_input(self) -> None:
        while True:
            try:
                key = self.key_queue.get_nowait()
            except Empty:
                break
            had_tag_selection = bool(self.input.selected_change_ids())
            self.input.handle_key(key)
            self.needs_visual_update = True
            # Paint a newly selected tag before consuming any queued confirmation.
            if not self.running or (not had_tag_selection and self.input.selected_change_ids()):
                break

    def _check_pending_editor(self, live: Live) -> None:
        if self.pending_editor:
            target = self.pending_editor
            self.pending_editor = None

            if target == "changes":
                try:
                    self.changes.save_changes()
                except Exception as exc:
                    self.status_msg = f"[red]Could not save changes before editing: {exc}[/red]"
                    _log.error("save before editor failed: %s", exc)
                    self.needs_visual_update = True
                    return

            if self._live_board is not None:
                self._live_board.publish(None)
            live.stop()
            try:
                self._run_editor(target)
                self.reload_config(force=True)
            finally:
                live.start()
            self.needs_visual_update = True


def main() -> None:
    import argparse
    import sys

    from gcd.cli import add, board
    from gcd.cli.query import run as query_run
    from gcd.core.config import generate_example_config
    from gcd.core.logs import setup_logging
    from gcd.core.paths import default_config_path

    parser = argparse.ArgumentParser(prog="gcd", description="Gerrit Changes Dashboard")
    parser.add_argument(
        "-c",
        "--config",
        default=default_config_path(),
        help="Path to TOML config file (default: %(default)s)",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="Generate example config, then exit",
    )
    parser.add_argument(
        "--clear-cache",
        action="store_true",
        help="Delete the SSH data cache file before starting",
    )

    subparsers = parser.add_subparsers(dest="command")
    query_parser = subparsers.add_parser("query", help="Run a Gerrit search and exit")

    instance_group = query_parser.add_mutually_exclusive_group()
    instance_group.add_argument("--instance", help="Query a single configured instance by name")
    instance_group.add_argument("--all-instances", action="store_true", help="Query every configured instance")

    owner_group = query_parser.add_mutually_exclusive_group()
    owner_group.add_argument("--mine", action="store_true", help="Filter by the instance's own email")
    owner_group.add_argument("--owner", help="Filter by owner email")

    query_parser.add_argument("--open", action="store_true", help="is:open")
    query_parser.add_argument("--submittable", action="store_true", help="is:submittable")
    query_parser.add_argument("--project", help="project:PATH")
    query_parser.add_argument("--hashtag", help="hashtag:NAME")
    query_parser.add_argument("--age", help="age:DURATION")
    query_parser.add_argument("--mergedafter", help="mergedafter:DATE (input DD-MM-YYYY)")
    query_parser.add_argument("--limit", type=int, help="limit:N")
    query_parser.add_argument("--json", action="store_true", help="Emit JSON instead of a table")

    board_parser = subparsers.add_parser("board", help=board.BOARD_HELP)
    board.configure_parser(board_parser)

    add_parser = subparsers.add_parser("add", help="Track Gerrit changes on the board")
    add.configure_parser(add_parser)

    completion_parser = subparsers.add_parser("completion", help="Generate a shell tab completion script")
    completion_parser.add_argument("shell", choices=("bash", "zsh"))
    completion_parser.add_argument("--json", action="store_true", help="Print the shell and script as JSON")

    args = parser.parse_args()
    if args.command == "completion":
        import shtab

        script = shtab.complete(parser, shell=args.shell) + "\n"
        if args.json:
            print(json.dumps({"shell": args.shell, "script": script}))
        else:
            sys.stdout.write(script)
        sys.exit(0)

    if args.command == "board":
        board.validate_args(board_parser, args)
    board_command = args.command in ("board", "add")
    config_path = Path(args.config)

    if args.init:
        generate_example_config(config_path)
        print(f"Created {config_path} - edit it and run again.")
        sys.exit(0)

    if not config_path.exists():
        stream = sys.stderr if board_command else sys.stdout
        print(f"Config file not found: {config_path}", file=stream)
        print("Run with --init to generate an example, or create it manually.", file=stream)
        sys.exit(1)

    try:
        config = AppConfig(config_path)
    except (OSError, ValueError) as ex:
        if not board_command:
            raise
        print(f"Could not load config {config_path}: {ex}", file=sys.stderr)
        sys.exit(1)

    if args.command == "board" and args.show_config:
        sys.exit(board.run(config, args))

    setup_logging(config.log_path)
    _log.info("startup config=%s logs=%s", config_path, config.log_path)

    if args.command == "query":
        sys.exit(query_run(config, args))
    if args.command == "board":
        sys.exit(board.run(config, args))
    if args.command == "add":
        sys.exit(add.run(config, args))

    try:
        with LiveBoard(config.changes_path) as live_board:
            if args.clear_cache:
                SshCache.clear_file(config.cache_path)
                _log.info("cleared cache=%s", config.cache_path)

            with NoEcho():
                app = App(config, live_board=live_board)
                app.run()
    except LiveBoardError as exc:
        print(f"gcd: {exc}", file=sys.stderr)
        sys.exit(1)
