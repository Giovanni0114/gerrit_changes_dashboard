"""XDG base directory resolution for system-wide installs."""

from pathlib import Path

import pytest

from gcd.core import paths

_XDG_VARS = {
    "config_dir": ("XDG_CONFIG_HOME", ".config"),
    "data_dir": ("XDG_DATA_HOME", ".local/share"),
    "cache_dir": ("XDG_CACHE_HOME", ".cache"),
    "state_dir": ("XDG_STATE_HOME", ".local/state"),
}


@pytest.mark.parametrize("func_name", list(_XDG_VARS))
def test_falls_back_to_home_when_xdg_unset(func_name, tmp_path, monkeypatch):
    env_var, fallback = _XDG_VARS[func_name]
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv(env_var, raising=False)

    assert getattr(paths, func_name)() == tmp_path / fallback / "gcd"


@pytest.mark.parametrize("func_name", list(_XDG_VARS))
def test_uses_xdg_env_var_when_set(func_name, tmp_path, monkeypatch):
    env_var, _ = _XDG_VARS[func_name]
    monkeypatch.setenv(env_var, str(tmp_path / "xdg"))

    assert getattr(paths, func_name)() == tmp_path / "xdg" / "gcd"


@pytest.mark.parametrize("func_name", list(_XDG_VARS))
def test_ignores_relative_xdg_env_var(func_name, tmp_path, monkeypatch):
    # XDG spec: relative paths are invalid and must be ignored.
    env_var, fallback = _XDG_VARS[func_name]
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(env_var, "relative/dir")

    assert getattr(paths, func_name)() == tmp_path / fallback / "gcd"


def test_default_config_path(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    assert paths.default_config_path() == Path(tmp_path) / "gcd" / "config.toml"
