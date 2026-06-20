"""Tests for slice 013: configurable LLM model via config.ini.

The model name is plumbed from the ``[llm]`` section of config.ini
through :class:`Config.llm` into the orchestrator. The default model
is ``gpt-4o-mini`` to match the prior hard-coded constant.
"""

from __future__ import annotations

from pathlib import Path

from lemonade_updater.config import Config, LLMConfig, load_config


def _write(tmp_path: Path, body: str) -> Path:
    cfg = tmp_path / "config.ini"
    cfg.write_text(body, encoding="utf-8")
    return cfg


def test_config_default_llm_model_is_gpt4o_mini() -> None:
    """A freshly constructed Config has ``llm.model == 'gpt-4o-mini'``."""
    config = Config(
        lemonade_repo_path=Path("/tmp/lemonade"),
        lemonade_rebase_branch="lemonade-fork",
    )
    assert isinstance(config.llm, LLMConfig)
    assert config.llm.model == "gpt-4o-mini"


def test_load_config_applies_default_llm_model(tmp_path: Path) -> None:
    """An INI without an ``[llm]`` section loads with model='gpt-4o-mini'."""
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n",
    )
    config = load_config(cfg)
    assert config.llm.model == "gpt-4o-mini"


def test_load_config_honors_llm_model(tmp_path: Path) -> None:
    """``[llm] model = ...`` is loaded onto ``Config.llm.model``."""
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n"
        "[llm]\n"
        "model = anthropic/claude-3-5-sonnet\n",
    )
    config = load_config(cfg)
    assert config.llm.model == "anthropic/claude-3-5-sonnet"
