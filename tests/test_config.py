"""Config loader tests for slice 010 keys (compose.file + smoke.base_url).

Slice 010 adds two optional keys to config.ini:

- ``compose.file`` (default ``compose.yaml``).
- ``smoke.base_url`` (default ``http://localhost:13305``).

These tests pin down the defaults and that user-supplied values
are reflected on the loaded :class:`Config`.
"""

from __future__ import annotations

from pathlib import Path

from lemonade_updater.config import Config, load_config


def _write(tmp_path: Path, body: str) -> Path:
    cfg = tmp_path / "config.ini"
    cfg.write_text(body, encoding="utf-8")
    return cfg


def test_load_config_applies_compose_and_smoke_defaults(tmp_path: Path) -> None:
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n",
    )
    config = load_config(cfg)
    assert isinstance(config, Config)
    # Defaults per slice 010 spec.
    assert config.compose_file == Path("compose.yaml")
    assert config.smoke_base_url == "http://localhost:13305"


def test_load_config_honors_compose_file(tmp_path: Path) -> None:
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n"
        "[compose]\n"
        "file = /srv/lemonade/docker-compose.yaml\n",
    )
    config = load_config(cfg)
    assert config.compose_file == Path("/srv/lemonade/docker-compose.yaml")


def test_load_config_honors_smoke_base_url(tmp_path: Path) -> None:
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n"
        "[smoke]\n"
        "base_url = http://localhost:9000\n",
    )
    config = load_config(cfg)
    assert config.smoke_base_url == "http://localhost:9000"
