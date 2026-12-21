import argparse
import json
import sys

from rich.console import Console
from rich.style import Style
from rich.table import Table
from rich.text import Text

from gcd.core.changes import Changes
from gcd.core.config import AppConfig
from gcd.core.gerrit import GerritCommunication, GerritQueryError, JsonRecord
from gcd.core.models import GerritInstance, TrackedChange

ChangeSelector = tuple[str | None, int]


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "selectors",
        metavar="CHANGE",
        nargs="+",
        type=_parse_selector,
        help="Gerrit number (search all instances), instance:number, or :number (default instance)",
    )
    parser.add_argument("--json", action="store_true", help="Print results as JSON")


def _parse_selector(value: str) -> ChangeSelector:
    instance, separator, number = value.rpartition(":")
    if ":" in instance or not number.isascii() or not number.isdecimal() or not number.lstrip("0"):
        raise argparse.ArgumentTypeError("expected a positive change number, instance:number, or :number")
    try:
        return (instance if separator else None), int(number)
    except ValueError as ex:
        raise argparse.ArgumentTypeError("change number is too large") from ex


def _resolve_change(
    config: AppConfig, comm: GerritCommunication, selector: ChangeSelector
) -> tuple[GerritInstance, JsonRecord]:
    instance_name, number = selector
    if instance_name is not None:
        instance = config.get_instance_by_name(instance_name) if instance_name else config.default_instance
        if instance is None:
            raise ValueError(f"Unknown Gerrit instance {instance_name!r}")
        change = comm.lookup_change_by_number(instance, number)
        if change is None:
            raise ValueError(f"Change not found on {instance.name}")
        return instance, change

    matches: list[tuple[GerritInstance, JsonRecord]] = []
    failures: list[str] = []
    for instance in config.instances:
        try:
            if (change := comm.lookup_change_by_number(instance, number)) is not None:
                matches.append((instance, change))
        except GerritQueryError as ex:
            failures.append(f"{instance.name}: {ex}")

    if len(matches) > 1:
        choices = ", ".join(f"{instance.name}:{number}" for instance, _ in matches)
        raise ValueError(f"Change number is ambiguous; use one of: {choices}")
    if failures:
        details = "; ".join(failures)
        raise ValueError(f"Could not verify a unique change ({details}); use instance:{number} or :{number}")
    if not matches:
        raise ValueError("Change not found on any configured instance")
    return matches[0]


def run(config: AppConfig, args: argparse.Namespace) -> int:
    comm = GerritCommunication()
    confirmed = []
    for selector in args.selectors:
        _, number = selector
        try:
            instance, change = _resolve_change(config, comm, selector)
        except (GerritQueryError, ValueError) as exc:
            name, _ = selector
            target = str(number) if name is None else f"{name}:{number}"
            print(f"gcd add: {target}: {exc}", file=sys.stderr)
            return 1
        confirmed.append((TrackedChange(number=number, instance=instance.name), change.get("url")))

    results = []
    try:
        changes = Changes(config.changes_path)
        tracked = {ch.id for ch in changes.get_all()}
        for ch, url in confirmed:
            status = "already_tracked"
            if ch.id not in tracked:
                changes.append(ch)
                tracked.add(ch.id)
                status = "added"
            results.append({"instance": ch.instance, "number": ch.number, "status": status, "url": url})
        changes.save_changes()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"gcd add: {config.changes_path}: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(results))
    else:
        table = Table("Instance", "Change", "Status", title="Track changes")
        for result in results:
            status = "Added" if result["status"] == "added" else "Already tracked"
            url = result["url"]
            style = Style(color="magenta", link=url if isinstance(url, str) else None)
            change = Text(str(result["number"]), style=style)
            table.add_row(Text(result["instance"]), change, status)
        Console().print(table)
    return 0
