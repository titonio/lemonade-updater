"""Tests for slice 017: ``[smoke] rocmfp4_recipe`` config key.

The rocmfp4-specific smoke is opt-in: a recipe name is set under
``[smoke] rocmfp4_recipe`` in config.ini. When absent or empty the
field is ``None`` and the smoke runner never fires a rocmfp4 smoke.
The default smoke (Gate C) is unaffected.
"""

from __future__ import annotations

from pathlib import Path

from lemonade_updater.config import Config, SmokeConfig, load_config


def _write(tmp_path: Path, body: str) -> Path:
    cfg = tmp_path / "config.ini"
    cfg.write_text(body, encoding="utf-8")
    return cfg


def test_config_default_smoke_has_no_rocmfp4_recipe() -> None:
    """A freshly constructed Config has ``smoke.rocmfp4_recipe is None``."""
    config = Config(
        lemonade_repo_path=Path("/tmp/lemonade"),
        lemonade_rebase_branch="lemonade-fork",
    )
    assert isinstance(config.smoke, SmokeConfig)
    assert config.smoke.rocmfp4_recipe is None


def test_load_config_without_smoke_section_leaves_recipe_none(tmp_path: Path) -> None:
    """An INI with no ``[smoke]`` section leaves ``rocmfp4_recipe`` None."""
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n",
    )
    config = load_config(cfg)
    assert config.smoke.rocmfp4_recipe is None


def test_load_config_with_empty_rocmfp4_recipe_returns_none(tmp_path: Path) -> None:
    """An INI with ``[smoke] rocmfp4_recipe =`` (empty) returns None."""
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n"
        "[smoke]\n"
        "rocmfp4_recipe =\n",
    )
    config = load_config(cfg)
    assert config.smoke.rocmfp4_recipe is None


def test_load_config_honors_rocmfp4_recipe(tmp_path: Path) -> None:
    """``[smoke] rocmfp4_recipe = <name>`` is loaded onto ``Config.smoke``."""
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n"
        "[smoke]\n"
        "rocmfp4_recipe = Qwen3.6-27B-ROCmFP4\n",
    )
    config = load_config(cfg)
    assert config.smoke.rocmfp4_recipe == "Qwen3.6-27B-ROCmFP4"


def test_load_config_keeps_smoke_base_url_default(tmp_path: Path) -> None:
    """Adding ``rocmfp4_recipe`` does not change the slice-010 smoke_base_url default."""
    cfg = _write(
        tmp_path,
        "[lemonade.repo]\n"
        "path = /tmp/lemonade\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n"
        "[smoke]\n"
        "rocmfp4_recipe = Qwen3.6-27B-ROCmFP4\n",
    )
    config = load_config(cfg)
    assert config.smoke_base_url == "http://localhost:13305"
