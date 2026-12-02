import argparse
import json
import sys
from datetime import UTC, datetime

from rich.console import Console
from rich.text import Text

from gcd.core.config import AppConfig
from gcd.core.gerrit import GerritCommunication, GerritQueryError, JsonRecord
from gcd.core.models import CommentRecord, GerritInstance

ChangeSelector = tuple[str | None, int]


def parse_selector(value: str) -> ChangeSelector:
    instance, separator, number = value.rpartition(":")
    if ":" in instance or not number.isascii() or not number.isdecimal() or not number.lstrip("0"):
        raise argparse.ArgumentTypeError("expected a positive change number, instance:number, or :number")
    try:
        return (instance if separator else None), int(number)
    except ValueError as ex:
        raise argparse.ArgumentTypeError("change number is too large") from ex


def _resolve_instance(config: AppConfig, comm: GerritCommunication, selector: ChangeSelector) -> GerritInstance:
    instance_name, number = selector
    if instance_name == "":
        return config.default_instance
    if instance_name is not None:
        instance = config.get_instance_by_name(instance_name)
        if instance is None:
            raise ValueError(f"Unknown Gerrit instance {instance_name!r}")
        return instance

    matches: list[GerritInstance] = []
    failures: list[str] = []
    for instance in config.instances:
        try:
            if comm.lookup_change_by_number(instance, number) is not None:
                matches.append(instance)
        except GerritQueryError as ex:
            failures.append(f"{instance.name}: {ex}")

    if len(matches) > 1:
        choices = ", ".join(f"{match.name}:{number}" for match in matches)
        raise ValueError(f"Change number is ambiguous; use one of: {choices}")
    if failures:
        details = "; ".join(failures)
        raise ValueError(f"Could not verify a unique change ({details}); use instance:{number} or :{number}")
    if not matches:
        raise ValueError("Change not found on any configured instance")
    return matches[0]


def _records(parent: JsonRecord, field: str) -> list[JsonRecord]:
    value = parent.get(field)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(record, dict) for record in value):
        raise ValueError(f"Invalid Gerrit response: expected an array of objects for {field}")
    return value


def _patch_set_number(patch_set: JsonRecord) -> int:
    number = str(patch_set.get("number"))
    if not number.isascii() or not number.isdecimal():
        raise ValueError("Invalid Gerrit response: missing or invalid patch set number")
    return int(number)


def _comment(record: JsonRecord, patch_set: int | None = None) -> CommentRecord:
    message = record.get("message")
    reviewer = record.get("reviewer")
    if not isinstance(message, str):
        raise ValueError("Invalid Gerrit response: missing or invalid comment message")
    if reviewer is not None and not isinstance(reviewer, dict):
        raise ValueError("Invalid Gerrit response: invalid comment reviewer")

    entry: CommentRecord = {
        "kind": "message" if patch_set is None else "inline",
        "message": message,
        "reviewer": reviewer,
    }
    if patch_set is not None:
        entry["patch_set"] = patch_set
    for field in ("timestamp", "file", "id"):
        if record.get(field) is not None:
            entry[field] = record[field]
    # Gerrit uses zero for file-level comments, which do not have a line number.
    if (line := record.get("line")) not in (None, 0, "0"):
        entry["line"] = line
    return entry


def _comment_entries(change: JsonRecord) -> list[CommentRecord]:
    entries = [_comment(record) for record in _records(change, "comments")]
    patch_sets = sorted(_records(change, "patchSets"), key=_patch_set_number)
    for patch_set in patch_sets:
        number = _patch_set_number(patch_set)
        entries.extend(_comment(record, number) for record in _records(patch_set, "comments"))
    return entries


def _display_timestamp(value: object) -> str:
    if isinstance(value, int):
        try:
            return datetime.fromtimestamp(value, tz=UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        except (OverflowError, OSError, ValueError):
            pass
    return str(value)


def _render(console: Console, instance: str, number: int, entries: list[CommentRecord]) -> None:
    console.print(Text(f"Comments for {instance}:{number}", style="bold"))
    if not entries:
        console.print("No published comments.")
        return

    for entry in entries:
        reviewer = entry["reviewer"]
        author = None
        if isinstance(reviewer, dict):
            author = reviewer.get("name") or reviewer.get("username") or reviewer.get("email")
        context = "Review message"
        if entry["kind"] == "inline":
            context = f"Patch set {entry['patch_set']}"
            if file := entry.get("file"):
                context += f" · {file}"
                if line := entry.get("line"):
                    context += f":{line}"
        if "timestamp" in entry:
            context += f" · {_display_timestamp(entry['timestamp'])}"

        console.print()
        console.print(Text(f"{author or 'Unknown author'} · {context}", style="bold"))
        console.print(Text(str(entry["message"])), soft_wrap=not console.is_terminal)


def run(
    config: AppConfig,
    args: argparse.Namespace,
    comm: GerritCommunication | None = None,
    console: Console | None = None,
) -> int:
    _, number = args.selector
    target = str(number)
    communication = comm if comm is not None else GerritCommunication()
    try:
        instance = _resolve_instance(config, communication, args.selector)
        target = f"{instance.name}:{number}"
        change = communication.lookup_change_by_number(instance, number, include_comments=True)
        if change is None:
            raise ValueError("Change not found")
        entries = _comment_entries(change)
    except (GerritQueryError, ValueError) as ex:
        print(f"gcd board comments: {target}: {ex}", file=sys.stderr)
        return 1

    if args.comments_json:
        print(json.dumps({"instance": instance.name, "number": number, "comments": entries}, indent=2))
    else:
        _render(console or Console(), instance.name, number, entries)
    return 0
