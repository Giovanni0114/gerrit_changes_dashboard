import json
from dataclasses import asdict
from enum import Enum
from urllib.parse import urlsplit

from rich.console import Console
from rich.style import Style
from rich.table import Table
from rich.text import Text

from gcd.core.config import AppConfig
from gcd.core.models import GerritInstance

_REDACTED = "[redacted]"
_PUBLIC_PLUGIN_SETTINGS = {
    "ci_errors": {"url"},
    "comment_catcher": {
        "start_gate_message",
        "start_check_message",
        "finish_messages",
        "buildset_link_prefix",
        "job_line_prefix",
        "success_labels",
        "failure_labels",
    },
}


def _safe_value(value: object) -> object:
    if isinstance(value, dict):
        return _REDACTED
    if isinstance(value, list):
        return [_safe_value(item) for item in value]
    if isinstance(value, str) and "://" in value:
        try:
            url = urlsplit(value)
        except ValueError:
            return _REDACTED
        if url.username is not None or url.query or url.fragment:
            return _REDACTED
    if isinstance(value, Enum):
        return value.value
    return value


def _instance_settings(instance: GerritInstance) -> dict[str, object]:
    settings: dict[str, object] = {
        "name": instance.name,
        "host": instance.host,
        "port": instance.port,
        "email": instance.email,
        "plugins_enabled": sorted(instance.enabled_plugins),
        "ci_mongodb_uri": _REDACTED if instance.ci_mongodb_uri else None,
    }
    if instance.http is not None:
        settings.update(
            http_url=instance.http.url,
            http_username=instance.http.username,
            http_password=_REDACTED if instance.http.password else None,
            http_timeout=instance.http.timeout,
            http_verify_tls=instance.http.verify_tls,
        )
    return settings


def _render_settings(console: Console, title: str, settings: dict[str, object]) -> None:
    table = Table("Setting", "Value", title=Text(title), title_style="bold")
    for key, value in settings.items():
        label = json.dumps(value, default=str, ensure_ascii=False) if not isinstance(value, str) else value
        link = label if label.startswith(("https://", "http://")) else None
        table.add_row(Text(key), Text(label, style=Style(link=link)))
    console.print(table)


def show(config: AppConfig, console: Console, json_output: bool) -> None:
    origin = {"config_path": str(config.path.absolute()), "default_instance": config.default_instance.name}
    settings = {key: _safe_value(value) for key, value in config.effective_settings().items()}
    columns = asdict(config.columns)
    instances = [_instance_settings(instance) for instance in config.instances]
    plugins = {
        instance.name: {
            name: {
                key: _safe_value(value) if key in _PUBLIC_PLUGIN_SETTINGS.get(name, ()) else _REDACTED
                for key, value in config.get_config_for_plugin(name, instance.name).items()
            }
            for name in sorted(instance.enabled_plugins)
        }
        for instance in config.instances
    }
    if json_output:
        print(
            json.dumps(
                {**origin, "config": settings, "columns": columns, "instances": instances, "plugins": plugins},
                default=str,
            )
        )
        return

    _render_settings(console, "Board configuration", {**origin, **settings})
    _render_settings(console, "Columns", columns)
    for instance in instances:
        _render_settings(console, f"Instance: {instance['name']}", instance)
    for instance_name, configured_plugins in plugins.items():
        for name, values in configured_plugins.items():
            if values:
                _render_settings(console, f"Plugin: {name} ({instance_name})", values)
