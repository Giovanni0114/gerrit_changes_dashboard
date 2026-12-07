import argparse

from gcd.core.config import AppConfig
from gcd.core.gerrit import GerritCommunication, GerritQueryError
from gcd.core.models import GerritInstance

ChangeSelector = tuple[str | None, int]
SELECTOR_HELP = "Change number (search all instances), instance:number, or :number (default instance)"


def parse_selector(value: str) -> ChangeSelector:
    instance, separator, number = value.rpartition(":")
    if ":" in instance or not number.isascii() or not number.isdecimal() or not number.lstrip("0"):
        raise argparse.ArgumentTypeError("expected a positive change number, instance:number, or :number")
    try:
        return (instance if separator else None), int(number)
    except ValueError as ex:
        raise argparse.ArgumentTypeError("change number is too large") from ex


def resolve_instance(config: AppConfig, comm: GerritCommunication, selector: ChangeSelector) -> GerritInstance:
    """Resolve a named instance locally, or verify a bare number on all instances."""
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
