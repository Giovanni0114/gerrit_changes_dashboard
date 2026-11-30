import os
from pathlib import Path

APP_NAME = "gcd"


def _xdg_dir(env_var: str, fallback: str) -> Path:
    value = os.environ.get(env_var, "")
    base = Path(value) if os.path.isabs(value) else Path.home() / fallback
    return base / APP_NAME


def config_dir() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", ".config")


def data_dir() -> Path:
    return _xdg_dir("XDG_DATA_HOME", ".local/share")


def cache_dir() -> Path:
    return _xdg_dir("XDG_CACHE_HOME", ".cache")


def state_dir() -> Path:
    return _xdg_dir("XDG_STATE_HOME", ".local/state")


def default_config_path() -> Path:
    return config_dir() / "config.toml"
