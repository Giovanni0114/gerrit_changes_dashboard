import os
import tomllib
from enum import Enum
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from gcd.core import paths
from gcd.core.logs import app_logger
from gcd.core.models import ColumnsConfig, GerritHttpConfig, GerritInstance

from .field import Field
from .parsers import (
    _bool_parser,
    _dir_path_parser,
    _enum_parser,
    _file_path_parser,
    _float_parser,
    _int_parser,
    _list_parser,
    _str_parser,
)

DEFAULT_INTERVAL = 30
DEFAULT_REFRESH_RATE = 20
DEFAULT_CHANGES_FILENAME = "changes.json"
DEFAULT_CACHE_FILENAME = "cache.json"
DEFAULT_LOG_DIRNAME = "log"
DEFAULT_HTTP_TIMEOUT = 10.0
DEFAULT_HTTP_VERIFY_TLS = True
HTTP_CONFIG_KEYS = frozenset(
    {
        "http_url",
        "http_username",
        "http_password",
        "http_timeout",
        "http_verify_tls",
    }
)


class Layout(Enum):
    DEFAULT = "default"
    INSTANCES = "per_instance"
    TAGS = "per_tags"
    PROJECTS = "per_projects"
    AGE = "by_age"


_FIELDS: list[Field] = [
    Field("interval", "interval", _int_parser(DEFAULT_INTERVAL, minimum=1), example="30"),
    Field("ui_refresh_rate", "ui_refresh_rate", _float_parser(DEFAULT_REFRESH_RATE, minimum=1), example="20"),
    Field(
        "layout",
        "default_layout",
        _enum_parser(Layout, Layout.DEFAULT),
        example=f'"{Layout.DEFAULT.value}"',
        comment=f"one of: {', '.join(layout.value for layout in Layout)}",
    ),
    Field(
        "changes_path",
        "changes_file",
        _file_path_parser(lambda: paths.data_dir() / DEFAULT_CHANGES_FILENAME),
        example='"~/.local/share/gcd/changes.json"',
        comment="relative paths resolve against this file's directory",
    ),
    Field(
        "cache_path",
        "cache_file",
        _file_path_parser(lambda: paths.cache_dir() / DEFAULT_CACHE_FILENAME),
        example='"~/.cache/gcd/cache.json"',
    ),
    Field(
        "log_path",
        "log_dir",
        _dir_path_parser(lambda: paths.state_dir() / DEFAULT_LOG_DIRNAME),
        example='"~/.local/state/gcd/log"',
    ),
    Field("show_header", "show_header", _bool_parser(False)),
    Field("show_ssh_counter", "show_ssh_counter", _bool_parser(False), example="false"),
    Field("hide_tags", "hide_tags", _list_parser(), example='["#HIDE"]'),
    Field("_editor", "editor", _str_parser(None), example='"vim"'),
]

_logger = app_logger()


def _parse_columns_config(data: dict) -> ColumnsConfig:
    raw = data.get("columns")
    if raw is None:
        return ColumnsConfig()
    if not isinstance(raw, dict):
        raise ValueError("Invalid [columns] section: expected a table")

    hide_ci = raw.get("hide_ci", False)
    if not isinstance(hide_ci, bool):
        raise ValueError("Invalid value for 'hide_ci' in [columns]: expected a boolean")

    hide_age = raw.get("hide_age", False)
    if not isinstance(hide_age, bool):
        raise ValueError("Invalid value for 'hide_age' in [columns]: expected a boolean")

    return ColumnsConfig(hide_ci=hide_ci, hide_age=hide_age)


def _parse_http_config(instance_name: str, data: dict) -> GerritHttpConfig | None:
    present_keys = HTTP_CONFIG_KEYS.intersection(data)
    if not present_keys:
        return None

    if "http_url" not in data:
        raise ValueError(f"Gerrit instance '{instance_name}' has HTTP options but no 'http_url'")

    raw_url = data["http_url"]
    if not isinstance(raw_url, str):
        raise ValueError(f"Gerrit instance '{instance_name}' has invalid 'http_url': expected a string")

    try:
        parsed = urlsplit(raw_url)
        _ = parsed.port
    except ValueError as ex:
        raise ValueError(f"Gerrit instance '{instance_name}' has invalid 'http_url'") from ex

    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Gerrit instance '{instance_name}' has invalid 'http_url': expected an absolute HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(
            f"Gerrit instance '{instance_name}' has invalid 'http_url': embedded credentials are not allowed"
        )
    if parsed.query or parsed.fragment:
        raise ValueError(
            f"Gerrit instance '{instance_name}' has invalid 'http_url': query and fragment are not allowed"
        )

    normalized_path = parsed.path.rstrip("/")
    if normalized_path == "/a" or normalized_path.endswith("/a"):
        raise ValueError(f"Gerrit instance '{instance_name}' has invalid 'http_url': omit Gerrit's '/a' prefix")

    username_present = "http_username" in data
    password_present = "http_password" in data
    if username_present != password_present:
        missing = "http_password" if username_present else "http_username"
        raise ValueError(f"Gerrit instance '{instance_name}' must define '{missing}' for HTTP basic authentication")

    username = data.get("http_username")
    password = data.get("http_password")
    if username_present and (not isinstance(username, str) or not username):
        raise ValueError(f"Gerrit instance '{instance_name}' has invalid 'http_username': expected a non-empty string")
    if password_present and (not isinstance(password, str) or not password):
        raise ValueError(f"Gerrit instance '{instance_name}' has invalid 'http_password': expected a non-empty string")

    timeout = data.get("http_timeout", DEFAULT_HTTP_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout > 0:
        raise ValueError(f"Gerrit instance '{instance_name}' has invalid 'http_timeout': expected a positive number")

    verify_tls = data.get("http_verify_tls", DEFAULT_HTTP_VERIFY_TLS)
    if not isinstance(verify_tls, bool):
        raise ValueError(f"Gerrit instance '{instance_name}' has invalid 'http_verify_tls': expected a boolean")

    url = urlunsplit((parsed.scheme, parsed.netloc, normalized_path, "", ""))
    return GerritHttpConfig(
        url=url,
        username=username,
        password=password,
        timeout=float(timeout),
        verify_tls=verify_tls,
    )


class AppConfig:
    path: Path
    _file_mtime: float

    interval: int
    ui_refresh_rate: float
    changes_path: Path
    cache_path: Path
    log_path: Path
    hide_tags: list[object]

    show_header: bool | None
    show_ssh_counter: bool
    layout: Layout = Layout.DEFAULT
    columns: ColumnsConfig
    instances: list[GerritInstance]
    _editor: str | None = None
    plugin_configs: dict[str, dict]
    plugin_configs_per_instance: dict[str, dict[str, dict]]

    def __init__(self, path: Path) -> None:
        self.path = path
        self.instances = []
        self.plugin_configs = {}
        self.plugin_configs_per_instance = {}
        self.load_config()

    def is_file_changed(self) -> bool:
        return self._mtime() != self._file_mtime

    def _mtime(self) -> float:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return 0.0

    def load_config(self) -> None:
        with self.path.open("rb") as fh:
            data = tomllib.load(fh)

        config_data = data.get("config")
        if config_data is None:
            raise ValueError(f"Missing [config] section in {self.path}")

        base_dir = self.path.parent
        for field in _FIELDS:
            setattr(self, field.attr, field.read(config_data, base_dir))

        self.columns = _parse_columns_config(data)
        if self.columns.hide_age and self.layout == Layout.AGE:
            self.layout = Layout.DEFAULT

        self.instances = []
        self.plugin_configs = {}
        self.plugin_configs_per_instance = {}

        self._parse_instances(data, config_data)
        self._parse_plugin_configs(data)
        self._file_mtime = self._mtime()

    def _parse_instances(self, data: dict, config_data: dict) -> None:
        default_port = config_data.get("default_port")
        default_email = config_data.get("default_email")
        default_plugins = config_data.get("default_plugins_enabled", [])

        for name, ins in data.get("instance", {}).items():
            host = ins.get("host")
            port = ins.get("port") or default_port

            if not (host and port):
                continue

            email = ins.get("email") or default_email
            enabled_plugins = frozenset(ins.get("plugins_enabled", []) + default_plugins)

            http = _parse_http_config(name, ins)
            ci_mongodb_uri = ins.get("ci_mongodb_uri", "")
            if not isinstance(ci_mongodb_uri, str):
                raise ValueError(f"Gerrit instance '{name}' has invalid 'ci_mongodb_uri': expected a string")
            self.instances.append(
                GerritInstance(
                    name=name,
                    host=host,
                    port=port,
                    email=email,
                    enabled_plugins=enabled_plugins,
                    http=http,
                    ci_mongodb_uri=ci_mongodb_uri.strip() or None,
                )
            )

        if not self.instances:
            raise ValueError("No Gerrit instances configured. Please specify at least one instance in the config file.")

        names = [ins.name for ins in self.instances]
        if len(set(names)) != len(names):
            raise ValueError("Instance names must be unique.")

    def _parse_plugin_configs(self, data: dict) -> None:
        for name, conf in data.get("plugin", {}).items():
            self.plugin_configs[name] = {}
            self.plugin_configs_per_instance[name] = {}

            for key, value in conf.items():
                if isinstance(value, dict):
                    self.plugin_configs_per_instance[name][key] = value
                else:
                    self.plugin_configs[name][key] = value

    def get_config_for_plugin(self, plugin_name: str, instance: str) -> dict:
        plugin_config = self.plugin_configs.get(plugin_name, {}).copy()
        instance_config = self.plugin_configs_per_instance.get(plugin_name, {}).get(instance, {})

        plugin_config.update(instance_config)

        return plugin_config

    def effective_settings(self) -> dict[str, object]:
        return {field.key: getattr(self, field.attr) for field in _FIELDS} | {"editor": self.editor}

    @property
    def default_instance(self) -> GerritInstance:
        if len(self.instances) == 0:
            raise ValueError("No Gerrit instances configured")
        return self.instances[0]

    def get_instance_by_name(self, name: str) -> GerritInstance | None:
        for ins in self.instances:
            if ins.name == name:
                return ins
        return None

    @property
    def editor(self) -> str | None:
        return self._editor or os.environ.get("EDITOR") or None

    @property
    def ui_refresh_interval_sec(self) -> float:
        return 1 / self.ui_refresh_rate

    def available_layouts(self) -> list[Layout]:
        return [layout for layout in Layout if not (self.columns.hide_age and layout == Layout.AGE)]

    def next_layout(self) -> Layout:
        layouts = self.available_layouts()
        try:
            current_index = layouts.index(self.layout)
        except ValueError:
            self.layout = layouts[0]
            return self.layout
        self.layout = layouts[(current_index + 1) % len(layouts)]
        return self.layout

    def get_all_enabled_plugins(self) -> set[str]:
        enabled_plugins: set[str] = set()
        for ins in self.instances:
            enabled_plugins.update(ins.enabled_plugins)
        return enabled_plugins

    def get_enabled_plugins_per_instance(self) -> dict[str, frozenset[str]]:
        return {ins.name: ins.enabled_plugins for ins in self.instances}


def generate_example_config(path: Path) -> None:
    if path.exists():
        print(f"Config file already exists at {path}, not overwriting.")
        return

    lines = [
        "[config]",
        'default_host = "gerrit.example.com"',
        "default_port = 22",
        '# default_email = "you@example.com"',
        "# default_plugins_enabled = []",
        "",
    ]

    for field in _FIELDS:
        if field.example is None:
            continue
        line = f"# {field.key} = {field.example}"
        if field.comment:
            line += f"  # {field.comment}"
        lines.append(line)

    lines += [
        "",
        "# [columns]",
        "# hide_ci = false",
        "# hide_age = false",
        "",
        "# [instance.test]",
        '# host = "localhost"',
        "# port = 22",
        '# email = "you@example.com"',
        "# plugins_enabled = []",
        '# http_url = "https://gerrit.example.com"',
        '# http_username = "you"',
        '# http_password = "secret-or-http-token"  # plaintext; protect this file',
        "# http_timeout = 10",
        "# http_verify_tls = true",
        '# ci_mongodb_uri = "mongodb://reports.example.com"  # optional running-job count',
    ]

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
