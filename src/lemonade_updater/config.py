"""Loader for the project-root config.ini.

config.ini holds runtime configuration for lemonade-updater. At minimum
it must specify the absolute path to the Fork (`lemonade.repo.path`)
and the branch within the Fork that is rebased onto Upstream
(`lemonade.rebase.branch`).

Per CONTEXT.md, there are no silent defaults for these keys: a missing
or empty value is a hard ConfigError. The agent cannot run a Rebase
without both pieces of information.
"""

from __future__ import annotations

import configparser
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from lemonade_updater.errors import ConfigError


class Config(BaseModel):
    """Validated configuration for lemonade-updater.

    Attributes:
        lemonade_repo_path: Absolute path to the local Fork (the
            working copy of lemonade-server.ai that holds the user's
            custom changes).
        lemonade_rebase_branch: Branch name within the Fork that is
            rebased onto Upstream `main`.
    """

    model_config = ConfigDict(frozen=True)

    lemonade_repo_path: Path
    lemonade_rebase_branch: str


def load_config(path: Path) -> Config:
    """Load and validate config.ini at ``path``.

    Reads the two required keys — ``lemonade.repo.path`` and
    ``lemonade.rebase.branch`` — from the INI file. Raises
    ``ConfigError`` if the file is missing, unreadable, or missing a
    required key. No silent defaults.

    Args:
        path: Filesystem path to the config.ini file.

    Returns:
        A validated :class:`Config` instance.

    Raises:
        ConfigError: If the file cannot be read or a required key is
            missing or empty.
    """
    if not path.exists():
        raise ConfigError(f"config.ini not found at {path}")

    parser = configparser.ConfigParser()
    try:
        parser.read(path, encoding="utf-8")
    except configparser.Error as exc:
        raise ConfigError(f"failed to parse config.ini at {path}: {exc}") from exc

    try:
        repo_path_str = parser.get("lemonade.repo", "path").strip()
        branch = parser.get("lemonade.rebase", "branch").strip()
    except (configparser.NoSectionError, configparser.NoOptionError) as exc:
        raise ConfigError(f"missing required key in config.ini: {exc}") from exc

    if not repo_path_str:
        raise ConfigError("lemonade.repo.path is empty in config.ini")
    if not branch:
        raise ConfigError("lemonade.rebase.branch is empty in config.ini")

    return Config(
        lemonade_repo_path=Path(repo_path_str).expanduser(),
        lemonade_rebase_branch=branch,
    )
