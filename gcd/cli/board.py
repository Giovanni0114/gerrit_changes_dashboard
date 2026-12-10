import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest

from rich.console import Console, Group
from rich.panel import Panel
from rich.style import Style
from rich.table import Table
from rich.text import Text

from gcd.cli import board_comments
from gcd.cli.board_selector import SELECTOR_HELP, ChangeSelector, parse_selector, resolve_instance
from gcd.cli.query import render_table
from gcd.core.board_record import board_record
from gcd.core.cache import SshCache
from gcd.core.changes import Changes
from gcd.core.ci_jobs import ci_job_counts
from gcd.core.clipboard import copy_text
from gcd.core.config import AppConfig
from gcd.core.gerrit import GerritCommunication, GerritQueryError
from gcd.core.live_board import LiveBoardError, lookup_row, lookup_rows
from gcd.core.models import ApprovalEntry, ChangeIdentifier, GerritInstance, TrackedChange

_SUBCOMMAND_HELP = {
    "add": "Add Gerrit changes to the TUI board",
    "comments": "Show published comments on a Gerrit change",
    "instances": "List configured Gerrit instances",
}
BOARD_HELP = f"List tracked changes or run: {', '.join(_SUBCOMMAND_HELP)}"


def has_row_operand(argv: list[str]) -> bool:
    """Recognize `board #N` without mistaking a global config value for `board`."""
    arguments = iter(argv)
    for arg in arguments:
        option, equals, _ = arg.partition("=")
        if arg == "-c" or (len(option) > 2 and "--config".startswith(option) and not equals):
            next(arguments, None)
        elif not arg.startswith("-"):
            return arg == "board" and next(arguments, "").startswith("#")
    return False


def parse_row_selector(value: str) -> int:
    number = value.removeprefix("#")
    if not value.startswith("#") or not number.isascii() or not number.isdecimal() or not number.lstrip("0"):
        raise argparse.ArgumentTypeError("expected a positive TUI row number, such as '#12'")
    try:
        return int(number)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("TUI row number is too large") from exc


def configure_parser(parser: argparse.ArgumentParser, *, live_row: bool = False) -> None:
    parser.add_argument("--json", action="store_true", help="List tracked changes as JSON instead of tables")
    parser.add_argument("--reload", action="store_true", help="Refresh tracked changes from Gerrit and update cache")
    if live_row:
        parser.add_argument("row_index", metavar="'#N'", type=parse_row_selector)
        parser.add_argument("-s", dest="copy_number", action="store_true", help="Copy the Gerrit number to clipboard")
        return

    parser.epilog = "Use gcd board '#N' [-s] [--json] to show a live TUI row. Quote '#N'; -s copies its Gerrit number."
    operations = parser.add_subparsers(dest="board_operation", title="subcommands")
    subcommands = {name: operations.add_parser(name, help=help_text) for name, help_text in _SUBCOMMAND_HELP.items()}
    add = subcommands["add"]
    add.add_argument("selectors", metavar="change", nargs="+", type=parse_selector, help=SELECTOR_HELP)
    comments = subcommands["comments"]
    comments.add_argument("selector", metavar="change", type=parse_selector, help=SELECTOR_HELP)
    comments.add_argument("--json", dest="comments_json", action="store_true", help="Emit JSON instead of text")


def _add(config: AppConfig, selectors: list[ChangeSelector], comm: GerritCommunication | None) -> int:
    communication = comm if comm is not None else GerritCommunication()
    confirmed: list[TrackedChange] = []
    for selector in selectors:
        instance_name, number = selector
        target = str(number) if instance_name is None else f"{instance_name}:{number}"
        try:
            instance = resolve_instance(config, communication, selector)
            target = f"{instance.name}:{number}"
            # Bare numbers were already verified while resolving their instance.
            if instance_name is not None and communication.lookup_change_by_number(instance, number) is None:
                raise ValueError("Change not found")
        except (GerritQueryError, ValueError) as ex:
            print(f"gcd board add: {target}: {ex}", file=sys.stderr)
            return 1
        confirmed.append(TrackedChange(number=number, instance=instance.name))

    messages = []
    try:
        changes = Changes(config.changes_path)
        tracked = {ch.id for ch in changes.get_all()}
        for ch in confirmed:
            target = f"{ch.instance}:{ch.number}"
            if ch.id in tracked:
                messages.append(f"Already tracked {target}")
            else:
                changes.append(ch)
                tracked.add(ch.id)
                messages.append(f"Added {target}")
        changes.save_changes()
    except (OSError, ValueError, RuntimeError) as ex:
        print(f"gcd board add: {config.changes_path}: {ex}", file=sys.stderr)
        return 1

    for message in messages:
        print(message)
    return 0


def _render(
    console: Console,
    records: list[dict],
    assignments: dict[ChangeIdentifier, list[int]],
) -> None:
    rows = []
    seen: set[ChangeIdentifier] = set()
    for record in records:
        change = ChangeIdentifier(record["number"], record["instance"])
        indices = assignments.get(change, [])
        if indices and change in seen:
            continue
        seen.add(change)
        rows.append(
            {
                **record,
                "indices": indices,
                "project": record["project"] or "?",
                "subject": record["subject"] or "?",
            }
        )

    rows.sort(key=lambda row: row["indices"][0] if row["indices"] else float("inf"))
    render_table(console, "Board", rows, show_board_columns=True)


def _render_details(console: Console, index: int, record: dict) -> None:
    status = "Open"
    status_style = "cyan"
    if record.get("submitted"):
        status = "Merged"
        status_style = "green"
    elif record.get("abandoned"):
        status = "Abandoned"
        status_style = "yellow"

    owner = ", ".join(str(value) for value in (record.get("owner") or {}).values() if value)
    fields = (
        ("Index", f"#{index}"),
        ("Change", record["number"]),
        ("Instance", record["instance"]),
        ("Subject", record.get("subject")),
        ("Project", record.get("project")),
        ("Owner", owner),
        ("URL", record.get("url")),
        ("Status", status),
        ("Work in progress", "Yes" if record.get("is_wip") else "No"),
        ("Patch set", record.get("current_patchset_number")),
        ("Revision", record.get("current_revision")),
        ("Passed CI jobs", record.get("ci_passed_jobs")),
        ("Running CI jobs", record.get("ci_running_jobs")),
        ("Failed CI jobs", record.get("ci_failed_jobs")),
    )
    styles = {"Change": "bold magenta", "Status": status_style, "Passed CI jobs": "green", "Failed CI jobs": "red"}
    if url := record.get("url"):
        styles["URL"] = Style(color="cyan", underline=True, link=url)
    metadata = [
        Text.assemble((f"{label}: ", "bold"), (str(value) if value not in (None, "") else "—", styles.get(label, "")))
        for label, value in fields
    ]
    comments = [Text(comment) for comment in record.get("comments") or []]
    votes = []
    for approval in record.get("approvals") or []:
        value = str(approval["value"])
        try:
            vote = int(value)
        except ValueError:
            vote = 0
        style = "green" if vote > 0 else "red" if vote < 0 else "dim"
        line = Text.assemble((f"{approval['label']}: ", "bold"), (value, style))
        if reviewer := approval.get("by"):
            line.append(f" ({reviewer})", style="dim")
        votes.append(line)

    for title, lines in (("Change details", metadata), ("Tracked comments", comments), ("Approvals", votes)):
        content = Group(*lines) if lines else Text("(none)", style="dim")
        console.print(Panel(content, title=title, title_align="left", border_style="cyan", expand=False))

    if job_names := record.get("ci_job_names"):
        table = Table(box=None, pad_edge=False)
        table.add_column("Good jobs", style="green", overflow="fold")
        table.add_column("Running jobs", overflow="fold")
        table.add_column("Failed jobs", style="red", overflow="fold")
        for names in zip_longest(
            *(job_names.get(outcome, ()) for outcome in ("passed", "running", "failed")), fillvalue=""
        ):
            table.add_row(*(Text(name) for name in names))
        console.print(Panel(table, title="CI jobs", title_align="left", border_style="cyan", expand=False))


def _apply_query_result(ch: TrackedChange, data: dict) -> None:
    ch.subject = data.get("subject")
    ch.project = data.get("project")
    owner = data.get("owner")
    ch.owner = owner.copy() if isinstance(owner, dict) else None
    ch.url = data.get("url")

    patch_set = data.get("currentPatchSet") or {}
    ch.current_revision = patch_set.get("revision")
    patchset_number = patch_set.get("number")
    ch.current_patchset_number = int(patchset_number) if patchset_number is not None else None
    ch.approvals = [
        ApprovalEntry(
            label=approval.get("type", "?"),
            value=approval.get("value", ""),
            by=(approval.get("by") or {}).get("name", ""),
        )
        for approval in patch_set.get("approvals", [])
    ]
    ch.submitted = any(approval.is_submitted() for approval in ch.approvals)
    ch.abandoned = data.get("status") == "ABANDONED"
    ch.is_wip = bool(data.get("wip", False))


def _reload_one(comm: GerritCommunication, instance: GerritInstance, ch: TrackedChange) -> dict:
    return comm.query_change(instance, str(ch.number))


def _refresh_ci(config: AppConfig, changes: list[TrackedChange], records: list[dict]) -> None:
    patchsets: dict[GerritInstance, dict[int, int]] = {}
    eligible = []
    for ch, record in zip(changes, records, strict=True):
        if "error" in record or ch.disabled or ch.deleted or ch.current_patchset_number is None:
            continue
        instance = config.get_instance_by_name(ch.instance)
        if instance is not None and instance.ci_mongodb_uri:
            patchsets.setdefault(instance, {})[ch.number] = ch.current_patchset_number
            eligible.append((instance, record))

    counts = {instance: ci_job_counts(instance, numbers) for instance, numbers in patchsets.items()}
    for instance, record in eligible:
        number = record["number"]
        if patchsets[instance][number] == record["current_patchset_number"] and (count := counts[instance].get(number)):
            record["ci_passed_jobs"] = count.passed
            record["ci_running_jobs"] = count.running
            record["ci_failed_jobs"] = count.failed


def _use_live_ci(changes: list[TrackedChange], records: list[dict], live_rows: list[dict]) -> None:
    rows_by_patchset = {
        (row["instance"], row["number"], row["current_patchset_number"]): row
        for row in live_rows
        if row.get("current_patchset_number") is not None
    }
    for ch, record in zip(changes, records, strict=True):
        if not (ch.disabled or ch.deleted):
            row = rows_by_patchset.get((ch.instance, ch.number, ch.current_patchset_number))
            if row is not None:
                record["ci_passed_jobs"] = row.get("ci_passed_jobs")
                record["ci_running_jobs"] = row.get("ci_running_jobs")
                record["ci_failed_jobs"] = row.get("ci_failed_jobs")


def _reload(
    config: AppConfig,
    changes: list[TrackedChange],
    comm: GerritCommunication | None,
) -> list[dict]:
    communication = comm or GerritCommunication()
    query_items: list[tuple[int, GerritInstance, TrackedChange]] = []
    records: list[dict | None] = [None] * len(changes)
    refreshed: list[TrackedChange] = []

    for index, ch in enumerate(changes):
        instance = config.get_instance_by_name(ch.instance)
        if instance is None:
            records[index] = board_record(ch, f'unknown instance "{ch.instance}"')
        else:
            query_items.append((index, instance, ch))

    if query_items:
        with ThreadPoolExecutor(max_workers=len(query_items)) as pool:
            futures = [
                (index, ch, pool.submit(_reload_one, communication, instance, ch))
                for index, instance, ch in query_items
            ]
            for index, ch, future in futures:
                try:
                    data = future.result()
                except Exception as ex:
                    records[index] = board_record(ch, str(ex))
                    continue
                if "error" in data:
                    records[index] = board_record(ch, str(data["error"]))
                    continue
                _apply_query_result(ch, data)
                refreshed.append(ch)
                records[index] = board_record(ch)

    if refreshed:
        latest_cache = SshCache(config.cache_path)
        for ch in refreshed:
            latest_cache.cache(ch)
        latest_cache.save_file()
    return [record for record in records if record is not None]


def run(
    config: AppConfig,
    args: argparse.Namespace,
    comm: GerritCommunication | None = None,
    console: Console | None = None,
) -> int:
    if (index := getattr(args, "row_index", None)) is not None:
        try:
            record = lookup_row(config.changes_path, index)
        except LiveBoardError as exc:
            print(f"gcd board #{index}: {exc}", file=sys.stderr)
            return 1
        record.setdefault("ci_passed_jobs", None)
        record.setdefault("ci_running_jobs", None)
        record.setdefault("ci_failed_jobs", None)
        if args.json:
            record.pop("ci_job_names", None)
            print(json.dumps([record], indent=2))
        else:
            _render_details(console or Console(), index, record)
        if getattr(args, "copy_number", False):
            try:
                copy_text(str(record["number"]))
            except RuntimeError as exc:
                print(f"gcd board #{index}: could not copy to clipboard: {exc}", file=sys.stderr)
                return 1
        return 0

    operation = getattr(args, "board_operation", None)
    if operation == "add":
        return _add(config, args.selectors, comm)
    if operation == "comments":
        return board_comments.run(config, args, comm, console)
    if operation == "instances":
        default = config.default_instance.name
        for instance in config.instances:
            marker = "\t(default)" if instance.name == default else ""
            print(f"{instance.name}\t{instance.host}\t{instance.port}{marker}")
        return 0

    changes = Changes(config.changes_path).get_all()
    if not changes:
        if args.json:
            print("[]")
        return 0

    cache = SshCache(config.cache_path)
    records: list[dict] = []
    for ch in changes:
        cached = cache.has(ch)
        cache.hydrate(ch)
        error = None if cached else "no cached data; run board --reload"
        records.append(board_record(ch, error))

    live_rows = []
    if not args.reload or not args.json:
        try:
            live_rows = lookup_rows(config.changes_path)
        except LiveBoardError:
            pass

    if args.reload:
        records = _reload(config, changes, comm)
        _refresh_ci(config, changes, records)
    else:
        _use_live_ci(changes, records, live_rows)

    if args.json:
        print(json.dumps(records, indent=2))
    else:
        for record in records:
            if error := record.get("error"):
                print(f"[{record['instance']}] change {record['number']}: {error}", file=sys.stderr)
        assignments: dict[ChangeIdentifier, list[int]] = {}
        for index, row in enumerate(live_rows, 1):
            assignments.setdefault(ChangeIdentifier(row["number"], row["instance"]), []).append(index)
        _render(console or Console(), records, assignments)

    return int(any("error" in record for record in records))
