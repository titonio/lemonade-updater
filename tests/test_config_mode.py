"""Tests for the slice 012 ``mode`` key on :class:`Config`.

The mode key is documentation/intent only: it records whether the
config is targeting the local fixture or the operator's real
production fork. The orchestrator does not branch on the value; it
exists so the operator can grep a config.ini and immediately tell
which profile a given deployment is running.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from lemonade_updater.config import Config, load_config


def _write(tmp_path: Path, body: str) -> Path:
    cfg = tmp_path / "config.ini"
    cfg.write_text(body, encoding="utf-8")
    return cfg


def test_config_default_mode_is_fixture() -> None:
    """A freshly constructed Config has ``mode == 'fixture'``."""
    config = Config(
        lemonade_repo_path=Path("/tmp/lemonade"),
        lemonade_rebase_branch="lemonade-fork",
    )
    assert config.mode == "fixture"


def test_load_config_applies_default_mode_fixture(tmp_path: Path) -> None:
    """An INI without a ``[profile]`` section loads with ``mode='fixture'``."""
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\npath = /tmp/lemonade\n[lemonade.rebase]\nbranch = lemonade-fork\n",
    )
    config = load_config(cfg)
    assert config.mode == "fixture"


def test_load_config_honors_mode_production(tmp_path: Path) -> None:
    """``[profile] mode = production`` is loaded onto the Config."""
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /srv/lemonade-prod\n"
        "[lemonade.rebase]\n"
        "branch = production\n"
        "[profile]\n"
        "mode = production\n",
    )
    config = load_config(cfg)
    assert config.mode == "production"


def test_load_config_rejects_invalid_mode(tmp_path: Path) -> None:
    """``mode = oops`` is not a valid literal -- ``load_config`` raises ConfigError."""
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n"
        "[profile]\n"
        "mode = oops\n",
    )
    with pytest.raises(ValidationError):
        load_config(cfg)
