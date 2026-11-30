"""Default state/cache/log locations follow XDG; explicit paths stay config-relative."""

import pytest

from gcd.core.config import AppConfig, generate_example_config

_MINIMAL = """
[config]
default_port = 29418
{extra}

[instance.prod]
host = "gerrit.example.com"
"""


@pytest.fixture
def xdg(tmp_path, monkeypatch):
    for var, sub in (
        ("XDG_DATA_HOME", "data"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_STATE_HOME", "state"),
        ("XDG_CONFIG_HOME", "config"),
    ):
        monkeypatch.setenv(var, str(tmp_path / sub))
    return tmp_path


def _write_config(tmp_path, extra: str = ""):
    cfg_dir = tmp_path / "cfgdir"
    cfg_dir.mkdir(exist_ok=True)
    cfg = cfg_dir / "config.toml"
    cfg.write_text(_MINIMAL.format(extra=extra))
    return cfg


def test_defaults_resolve_to_xdg_dirs(xdg):
    config = AppConfig(_write_config(xdg))

    assert config.changes_path == xdg / "data" / "gcd" / "changes.json"
    assert config.cache_path == xdg / "cache" / "gcd" / "cache.json"
    assert config.log_path == xdg / "state" / "gcd" / "log"


def test_default_parent_dirs_are_created(xdg):
    AppConfig(_write_config(xdg))

    assert (xdg / "data" / "gcd").is_dir()
    assert (xdg / "cache" / "gcd").is_dir()


def test_explicit_relative_paths_resolve_against_config_dir(xdg):
    cfg = _write_config(xdg, 'changes_file = "./my.json"\ncache_file = "c.json"\nlog_dir = "logs"')

    config = AppConfig(cfg)

    assert config.changes_path == cfg.parent / "my.json"
    assert config.cache_path == cfg.parent / "c.json"
    assert config.log_path == cfg.parent / "logs"


def test_explicit_paths_expand_user(xdg, monkeypatch):
    monkeypatch.setenv("HOME", str(xdg))
    (xdg / "mine").mkdir()
    cfg = _write_config(xdg, 'changes_file = "~/mine/changes.json"\nlog_dir = "~/mine/log"')

    config = AppConfig(cfg)

    assert config.changes_path == xdg / "mine" / "changes.json"
    assert config.log_path == xdg / "mine" / "log"


def test_explicit_path_with_missing_parent_still_fails(xdg):
    cfg = _write_config(xdg, 'changes_file = "nope/changes.json"')

    with pytest.raises(ValueError, match="does not exist"):
        AppConfig(cfg)


def test_init_creates_config_parent_dir(tmp_path):
    target = tmp_path / "new" / "gcd" / "config.toml"

    generate_example_config(target)

    assert target.is_file()
