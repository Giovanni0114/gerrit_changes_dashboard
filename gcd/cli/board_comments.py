import re
from datetime import UTC, datetime

from rich.console import Console
from rich.panel import Panel
from rich.style import Style
from rich.text import Text

from gcd.core.config import AppConfig
from gcd.core.gerrit import GerritCommunication, JsonRecord
from gcd.core.models import CommentRecord

_URL = re.compile(r"https?://[^\s<>]+")
_MESSAGE_PATCH_SET = re.compile(r"^Patch Set ([0-9]+):")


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


def _comment_entries(change: JsonRecord, all_comments: bool) -> list[CommentRecord]:
    entries = [_comment(record) for record in _records(change, "comments")]
    patch_sets = sorted(_records(change, "patchSets"), key=_patch_set_number)
    if not all_comments and (entries or patch_sets):
        current = change.get("currentPatchSet")
        if not isinstance(current, dict):
            raise ValueError("Invalid Gerrit response: missing current patch set")
        number = _patch_set_number(current)
        entries = [
            entry
            for entry in entries
            if (match := _MESSAGE_PATCH_SET.match(entry["message"])) and int(match.group(1)) == number
        ]
        patch_sets = [patch_set for patch_set in patch_sets if _patch_set_number(patch_set) == number]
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


def linked_text(value: str) -> Text:
    text = Text(value)
    for match in _URL.finditer(text.plain):
        url = match.group().rstrip(".,;:")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        text.stylize(Style(link=url), match.start(), match.start() + len(url))
    return text


def render(console: Console, entries: list[CommentRecord]) -> None:
    console.print(Panel("Published Gerrit comments" if entries else "No published comments.", expand=False))
    if not entries:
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
        console.print(linked_text(str(entry["message"])), soft_wrap=not console.is_terminal)


def fetch(
    config: AppConfig,
    row: dict,
    comm: GerritCommunication | None = None,
    *,
    all_comments: bool = False,
) -> list[CommentRecord]:
    instance_name, number = row["instance"], row["number"]
    instance = config.get_instance_by_name(instance_name)
    if instance is None:
        raise ValueError(f"Unknown Gerrit instance {instance_name!r}")
    endpoint = row.get("ssh_endpoint")
    if endpoint is None:
        raise ValueError("The TUI row has no SSH endpoint; restart the TUI with this version of gcd")
    if endpoint != [instance.host, str(instance.port)]:
        raise ValueError(f"SSH endpoint for {instance_name!r} differs from the TUI; use its config file")
    communication = comm if comm is not None else GerritCommunication()
    change = communication.lookup_change_by_number(instance, number, include_comments=True)
    if change is None:
        raise ValueError(f"Change {number} not found on {instance_name}")
    return _comment_entries(change, all_comments)
