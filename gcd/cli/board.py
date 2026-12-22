import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from rich.console import Console, Group
from rich.panel import Panel
from rich.style import Style
from rich.table import Table
from rich.text import Text

from gcd.ci_display import CI_COLUMN_WIDTH, render_ci_counts
from gcd.cli import board_comments, board_config
from gcd.core.board_record import board_record
from gcd.core.cache import SshCache
from gcd.core.changes import Changes
from gcd.core.ci_jobs import CiJob, ci_job_counts
from gcd.core.clipboard import copy_text
from gcd.core.config import AppConfig
from gcd.core.gerrit import GerritCommunication, GerritQueryError, apply_gerrit_change
from gcd.core.live_board import LiveBoardError, lookup_row, lookup_rows
from gcd.core.models import ChangeIdentifier, GerritInstance, TrackedChange

BOARD_HELP = "Show tracked changes, a TUI row, or the board configuration"
_CI_STATUSES = {
    "running": ("● Running", "cyan"),
    "failed": ("✗ Complete · Failed", "red"),
    "passed": ("✓ Complete · Success", "green"),
}


def _parse_index(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or not value.lstrip("0"):
        raise argparse.ArgumentTypeError("expected a positive TUI row index, such as 12")
    try:
        return int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("TUI row number is too large") from exc


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("row_index", metavar="INDEX", nargs="?", type=_parse_index, help="Row index in the running TUI")
    parser.add_argument("-s", dest="copy_number", action="store_true", help="Copy the Gerrit number to the clipboard")
    comments = parser.add_mutually_exclusive_group()
    comments.add_argument("--comments", action="store_true", help="Show comments for the current patch set")
    comments.add_argument("--comments-all", action="store_true", help="Show comments from all patch sets")
    parser.add_argument("--json", action="store_true", help="Print results as JSON")
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--config", dest="show_config", action="store_true", help="Show effective TUI configuration")
    view.add_argument("--reload", action="store_true", help="Refresh tracked changes and update the cache")


def validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.row_index is None:
        if args.copy_number:
            parser.error("-s requires INDEX")
        if args.comments:
            parser.error("--comments requires INDEX")
        if args.comments_all:
            parser.error("--comments-all requires INDEX")
    elif args.show_config or args.reload:
        option = "--config" if args.show_config else "--reload"
        parser.error(f"{option} cannot be used with INDEX")


def _live_assignments(config: AppConfig) -> list[tuple[int, dict]]:
    try:
        rows = lookup_rows(config.changes_path)
    except LiveBoardError:
        return []

    endpoints = {instance.name: [instance.host, str(instance.port)] for instance in config.instances}
    assignments = []
    for index, row in enumerate(rows, 1):
        # Older snapshots omit the key; explicit null means the TUI had no endpoint.
        if "ssh_endpoint" in row:
            endpoint = row["ssh_endpoint"]
            if endpoint is None or endpoint != endpoints.get(row["instance"]):
                continue
        # Full-list errors come from the CLI's cache check or reload.
        row.pop("error", None)
        row.pop("ci_job_details", None)
        assignments.append((index, row))
    return assignments


def _with_indices(records: list[dict], live_assignments: list[tuple[int, dict]]) -> list[dict]:
    displayed: dict[ChangeIdentifier, dict] = {}
    for index, row in live_assignments:
        change = ChangeIdentifier(row["number"], row["instance"])
        displayed.setdefault(change, {**row, "indices": []})["indices"].append(index)

    indexed: dict[ChangeIdentifier, dict] = {}
    unassigned = []
    for record in records:
        change = ChangeIdentifier(record["number"], record["instance"])
        if change in displayed:
            indexed.setdefault(change, {**record, "indices": displayed[change]["indices"]})
        else:
            unassigned.append({**record, "indices": []})
    return [indexed.get(change, row) for change, row in displayed.items()] + unassigned


def _render_list(console: Console, records: list[dict]) -> None:
    if not records:
        console.print(Panel("No tracked changes.", title="Board", expand=False))
        return

    table = Table(title="Board", title_style="bold", expand=True)
    table.add_column("Index", style="dim")
    table.add_column("Instance", no_wrap=True)
    table.add_column("Number", style="magenta", no_wrap=True)
    table.add_column("Project", max_width=25, overflow="ellipsis")
    table.add_column("Subject", ratio=1)
    table.add_column("Owner", no_wrap=True, max_width=25)
    table.add_column("CI", justify="right", no_wrap=True, width=CI_COLUMN_WIDTH)
    for record in records:
        owner = record.get("owner") or {}
        table.add_row(
            Text(", ".join(map(str, record["indices"])) or "—"),
            Text(record["instance"]),
            Text(str(record["number"]), style=Style(link=record.get("url"))),
            Text(record.get("project") or "—"),
            Text(record.get("subject") or "—"),
            Text(owner.get("name") or owner.get("email") or owner.get("username") or "—"),
            render_ci_counts(record.get("ci_passed_jobs"), record.get("ci_running_jobs"), record.get("ci_failed_jobs")),
        )
    console.print(table)


def _render_ci_jobs(console: Console, record: dict) -> None:
    summary = None
    jobs: list[CiJob]
    if details := record.get("ci_job_details"):
        jobs = details["jobs"]
        total = details["total"]
        unit = "job" if total == 1 else "jobs"
        patchset = record["current_patchset_number"]
        summary = Text(f"{total} {unit} across all patchsets · {len(jobs)} on patchset {patchset}")
    else:
        # Older snapshots have job names but no patchset totals.
        jobs = [
            CiJob(name=name, status=None, outcome=outcome)
            for outcome, names in (record.get("ci_job_names") or {}).items()
            for name in names
        ]
        if not jobs:
            return

    table = Table(box=None, pad_edge=False)
    table.add_column("Job name", overflow="fold")
    table.add_column("Status")
    for job in jobs:
        status, outcome = job["status"], job["outcome"]
        label, style = _CI_STATUSES.get(outcome or "", ("", ""))
        if not label:
            label = "Complete" if status == "COMPLETED" else (status or "—").replace("_", " ").capitalize()
        table.add_row(Text(job["name"] or "—"), Text(label, style=style))

    content = Group(summary, Text(), table) if summary is not None and jobs else summary or table
    console.print(Panel(content, title="CI jobs", title_align="left", border_style="cyan", expand=False))


def _render_details(console: Console, record: dict) -> None:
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
        ("Index", record["indices"][0]),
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
    tracking_state = [name for name in ("waiting", "disabled", "deleted") if record.get(name)]
    if tracking_state:
        fields += (("Tracking", ", ".join(tracking_state)),)
    styles = {"Change": "bold magenta", "Status": status_style, "Passed CI jobs": "green", "Failed CI jobs": "red"}
    if url := record.get("url"):
        styles["URL"] = Style(color="cyan", underline=True, link=url)
    metadata = [
        Text.assemble((f"{label}: ", "bold"), (str(value) if value not in (None, "") else "—", styles.get(label, "")))
        for label, value in fields
    ]
    if error := record.get("error"):
        metadata.append(Text(f"Error: {error}", style="red"))
    comments = [board_comments.linked_text(comment) for comment in record.get("comments") or []]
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

    _render_ci_jobs(console, record)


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
            if count.job_names:
                record["ci_job_names"] = count.job_names


def _use_live_ci(changes: list[TrackedChange], records: list[dict], live_assignments: list[tuple[int, dict]]) -> None:
    rows_by_patchset = {
        (row["instance"], row["number"], row["current_patchset_number"]): row
        for _, row in live_assignments
        if row.get("current_patchset_number") is not None
    }
    for ch, record in zip(changes, records, strict=True):
        if not (ch.disabled or ch.deleted):
            row = rows_by_patchset.get((ch.instance, ch.number, ch.current_patchset_number))
            if row is not None:
                record["ci_passed_jobs"] = row.get("ci_passed_jobs")
                record["ci_running_jobs"] = row.get("ci_running_jobs")
                record["ci_failed_jobs"] = row.get("ci_failed_jobs")
                if job_names := row.get("ci_job_names"):
                    record["ci_job_names"] = job_names


def _reload(
    config: AppConfig,
    changes: list[TrackedChange],
    comm: GerritCommunication | None,
) -> list[dict]:
    communication = comm or GerritCommunication()
    grouped: dict[GerritInstance, list[tuple[int, TrackedChange]]] = {}
    records: list[dict | None] = [None] * len(changes)
    refreshed: list[TrackedChange] = []

    for index, ch in enumerate(changes):
        instance = config.get_instance_by_name(ch.instance)
        if instance is None:
            records[index] = board_record(ch, f'unknown instance "{ch.instance}"')
        else:
            grouped.setdefault(instance, []).append((index, ch))

    if grouped:
        with ThreadPoolExecutor(max_workers=len(grouped) or 1) as pool:
            futures = [
                (
                    group,
                    pool.submit(
                        communication.query_changes,
                        instance,
                        [str(ch.number) for _, ch in group],
                    ),
                )
                for instance, group in grouped.items()
            ]
            for group, future in futures:
                try:
                    results = future.result()
                except (OSError, RuntimeError, ValueError) as ex:
                    for index, ch in group:
                        records[index] = board_record(ch, str(ex))
                    continue
                for index, ch in group:
                    data = results.get(str(ch.number), {"error": "Change not found"})
                    if "error" in data:
                        records[index] = board_record(ch, str(data["error"]))
                        continue
                    apply_gerrit_change(ch, data)
                    refreshed.append(ch)
                    records[index] = board_record(ch)

    if refreshed:
        latest_cache = SshCache(config.cache_path)
        for ch in refreshed:
            latest_cache.cache(ch)
        latest_cache.save_file()
    return [record for record in records if record is not None]


def _show_row(
    config: AppConfig,
    args: argparse.Namespace,
    comm: GerritCommunication | None,
    console: Console,
) -> int:
    index = args.row_index
    try:
        record = lookup_row(config.changes_path, index)
    except LiveBoardError as exc:
        print(f"gcd board {index}: {exc}", file=sys.stderr)
        return 1

    record["indices"] = [index]
    for field in ("ci_passed_jobs", "ci_running_jobs", "ci_failed_jobs"):
        record.setdefault(field, None)

    # Use the same resolved change for both actions, even if the TUI repaints.
    if getattr(args, "copy_number", False):
        try:
            copy_text(str(record["number"]))
        except RuntimeError as exc:
            record["clipboard_copied"] = False
            record["clipboard_error"] = f"Could not copy to clipboard: {exc}"
        else:
            record["clipboard_copied"] = True
    if getattr(args, "comments", False) or getattr(args, "comments_all", False):
        try:
            record["gerrit_comments"] = board_comments.fetch(
                config, record, comm, all_comments=getattr(args, "comments_all", False)
            )
        except (GerritQueryError, ValueError) as exc:
            record["gerrit_comments_error"] = str(exc)

    if args.json:
        record.pop("ci_job_details", None)
        print(json.dumps([record]))
    else:
        _render_details(console, record)
        if record.get("clipboard_copied"):
            console.print(Text(f"Copied Gerrit change {record['number']} to the clipboard.", style="green"))
        if "gerrit_comments" in record:
            board_comments.render(console, record["gerrit_comments"])

    errors = [record[field] for field in ("clipboard_error", "gerrit_comments_error") if field in record]
    for error in errors:
        print(f"gcd board {index}: {error}", file=sys.stderr)
    return int(bool(errors))


def _load_board(config: AppConfig, reload: bool, comm: GerritCommunication | None) -> list[dict]:
    changes = Changes(config.changes_path).get_all()
    live_assignments = _live_assignments(config)
    if not changes:
        return _with_indices([], live_assignments)
    cache = SshCache(config.cache_path)
    for ch in changes:
        cache.hydrate(ch)

    if reload:
        records = _reload(config, changes, comm)
        _refresh_ci(config, changes, records)
    else:
        records = [board_record(ch, None if cache.has(ch) else "no cached data; run board --reload") for ch in changes]
        _use_live_ci(changes, records, live_assignments)
    return _with_indices(records, live_assignments)


def run(
    config: AppConfig,
    args: argparse.Namespace,
    comm: GerritCommunication | None = None,
    console: Console | None = None,
) -> int:
    console = console or Console()
    if getattr(args, "show_config", False):
        board_config.show(config, console, args.json)
        return 0
    if getattr(args, "row_index", None) is not None:
        return _show_row(config, args, comm, console)

    try:
        records = _load_board(config, args.reload, comm)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"gcd board: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(records))
    else:
        for record in records:
            if error := record.get("error"):
                print(f"[{record['instance']}] change {record['number']}: {error}", file=sys.stderr)
        _render_list(console, records)

    return int(any("error" in record for record in records))
