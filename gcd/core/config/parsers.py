from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import cast

Parser = Callable[[str, object, Path], object]

_TRUTHY = {"y", "yes", "1", "true"}


def _int_parser(default: int, *, minimum: int | None = None) -> Parser:
    def parse(name: str, raw: object, base_dir: Path) -> int:
        if raw is None:
            return default
        if not isinstance(raw, (str, int, float)):
            raise ValueError(f"Invalid value for '{name}': expected an integer, got {raw!r}")
        try:
            value = int(raw)
        except (TypeError, ValueError) as ex:
            raise ValueError(f"Invalid value for '{name}': expected an integer, got {raw!r}") from ex
        if minimum is not None and value < minimum:
            raise ValueError(f"'{name}' must be >= {minimum}, got {value}")
        return value

    return parse


def _float_parser(default: float, *, minimum: float | None = None) -> Parser:
    def parse(name: str, raw: object, base_dir: Path) -> float:
        if raw is None:
            return default
        if not isinstance(raw, (str, int, float)):
            raise ValueError(f"Invalid value for '{name}': expected a number, got {raw!r}")
        try:
            value = float(raw)
        except (TypeError, ValueError) as ex:
            raise ValueError(f"Invalid value for '{name}': expected a number, got {raw!r}") from ex
        if minimum is not None and value < minimum:
            raise ValueError(f"'{name}' must be >= {minimum}, got {value}")
        return value

    return parse


def _bool_parser(default: bool) -> Parser:
    def parse(name: str, raw: object, base_dir: Path) -> bool:
        if raw is None:
            return default
        return str(raw).strip().lower() in _TRUTHY

    return parse


def _enum_parser(enum_cls: type[Enum], default: Enum) -> Parser:
    def parse(name: str, raw: object, base_dir: Path) -> Enum:
        if raw is None:
            return default
        try:
            return enum_cls(raw)
        except ValueError as ex:
            valid = ", ".join(member.value for member in enum_cls)
            raise ValueError(f"Invalid value for '{name}': {raw!r}. Expected one of: {valid}") from ex

    return parse


def _str_parser(default: str | None = None) -> Parser:
    def parse(name: str, raw: object, base_dir: Path) -> str | None:
        if raw is None:
            return default
        if not isinstance(raw, str):
            raise ValueError(f"Invalid value for '{name}': expected a string, got {raw!r}")
        return raw

    return parse


def _list_parser(default: list[object] | None = None) -> Parser:
    def parse(name: str, raw: object, base_dir: Path) -> list[object] | None:
        if raw is None:
            return default
        if not isinstance(raw, list):
            raise ValueError(f"Invalid value for '{name}': expected a list, got {raw!r}")
        return cast(list[object], raw)

    return parse


def _explicit_path(name: str, raw: object, base_dir: Path) -> Path | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ValueError(f"Invalid value for '{name}': expected a path string, got {raw!r}")
    return (base_dir / Path(raw).expanduser()).resolve()


def _file_path_parser(default: Callable[[], Path]) -> Parser:
    def parse(name: str, raw: object, base_dir: Path) -> Path:
        path = _explicit_path(name, raw, base_dir)
        if path is None:
            path = default()
            path.parent.mkdir(parents=True, exist_ok=True)
            return path
        parent = path.parent
        if not parent.exists():
            raise ValueError(f"Directory for '{name}' does not exist: {parent}")
        if not parent.is_dir():
            raise ValueError(f"Directory for '{name}' is not a directory: {parent}")
        return path

    return parse


def _dir_path_parser(default: Callable[[], Path]) -> Parser:
    def parse(name: str, raw: object, base_dir: Path) -> Path:
        path = _explicit_path(name, raw, base_dir) or default()
        if path.exists() and not path.is_dir():
            raise ValueError(f"'{name}' exists but is not a directory: {path}")
        return path

    return parse
