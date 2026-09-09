"""Loader for the project-root config.ini.

config.ini holds runtime configuration for lemonade-updater. At minimum
it must specify the absolute path to the Fork (`lemonade.repo.path`)
and the branch within the Fork that is rebased onto Upstream
(`lemonade.rebase.branch`).

Per CONTEXT.md, there are no silent defaults for these keys: a missing
or empty value is a hard ConfigError. The agent cannot run a Rebase
without both pieces of information.

Slice 010 adds two optional keys with safe defaults:

- ``compose.file`` -- path to the docker-compose YAML file (default
  ``compose.yaml``, resolved relative to ``lemonade.repo.path``).
- ``smoke.base_url`` -- base URL for Gate C smoke tests (default
  ``http://localhost:13305``).
"""

from __future__ import annotations

import configparser
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from lemonade_updater.errors import ConfigError

# Default compose file (relative to the lemonade repo root).
DEFAULT_COMPOSE_FILE = Path("compose.yaml")

# Default base URL the smoke runner probes.
DEFAULT_SMOKE_BASE_URL = "http://localhost:13305"

# Slice 013: default LLM model name. Matches the prior hard-coded
# ``DEFAULT_LLM_MODEL`` constant in workflow.py so existing operators
# see no behavioral change unless they opt in via ``[llm] model = ...``
# in config.ini.
DEFAULT_LLM_MODEL = "gpt-4o-mini"

# Slice 012: profile mode is documentation/intent only. ``fixture``
# targets the local test fixture under ``fixtures/lemonade/``;
# ``production`` targets the operator's real fork. The orchestrator
# does not branch on the value -- it just records intent so the
# operator can grep config.ini and know which profile a deployment
# is using.
ProfileMode = Literal["fixture", "production"]
DEFAULT_MODE: ProfileMode = "fixture"


class LLMConfig(BaseModel):
    """LLM settings for the resolver.

    Slice 013 introduces a ``model`` field. The operator edits
    ``[llm] model = ...`` in config.ini to switch providers without
    touching code. Optional ``api_key`` lets the operator keep the
    credential in config.ini instead of an env var; when set it is
    forwarded to ``litellm.completion`` as ``api_key=...``. Litellm's
    own env-var lookups (e.g. ``OPENAI_API_KEY``, ``MINIMAX_API_KEY``)
    still take precedence when ``api_key`` is left blank.

    When the primary model fails completely (all retry attempts
    exhausted and raises :class:`LlmError`), the resolver will try
    a configured ``fallback_model`` with its own
    ``fallback_api_key`` and ``fallback_api_base`` settings.
    """

    model_config = ConfigDict(frozen=True)

    model: str = DEFAULT_LLM_MODEL
    api_key: str | None = None
    api_base: str | None = None
    timeout: int = 600
    fallback_model: str | None = None
    fallback_api_key: str | None = None
    fallback_api_base: str | None = None


class SmokeConfig(BaseModel):
    """Smoke-runner settings (slice 017).

    Slice 017 introduces an opt-in rocmfp4-specific smoke probe. When
    the operator sets ``[smoke] rocmfp4_recipe = <name>`` in
    config.ini the orchestrator fires a ``POST /v1/chat/completions``
    against that recipe after the default smoke, gated on a SHA delta
    in state.db. When the key is absent or empty the field is
    ``None`` and the orchestrator never fires a rocmfp4 smoke.
    """

    model_config = ConfigDict(frozen=True)

    rocmfp4_recipe: str | None = None


class RocmFP4Config(BaseModel):
    """ROCmFP4 staging settings (slice 018).

    Slice 018 inserts a pre-Gate-A preflight step that runs the
    upstream ``scripts/build-llamacpp-rocmfp4/build-and-stage.sh`` and
    authors a ``chore(rocmfp4): bump to <version>`` commit on the
    fork. This is opt-in: set ``[rocmfp4] enabled = true`` in
    config.ini to enable the step. The default is ``False`` so
    existing deployments see no change.
    """

    model_config = ConfigDict(frozen=True)

    enabled: bool = False


class StrixHaloConfig(BaseModel):
    """StrixHalo image-refresh settings.

    Post-Gate-C best-effort step that fires ``POST /v1/install`` for
    the ``llamacpp-strixhalo`` backend so its runtime image tracks the
    ``Nathanw1014/strix-halo-llamacpp`` fork tip (the server-side
    ``build-sha.txt`` gate makes it a no-op when unchanged). Opt-in:
    set ``[strixhalo] enabled = true`` in config.ini. Default ``False``
    so existing deployments see no change.
    """

    model_config = ConfigDict(frozen=True)

    enabled: bool = False


class Config(BaseModel):
    """Validated configuration for lemonade-updater.

    Attributes:
        lemonade_repo_path: Absolute path to the local Fork (the
            working copy of lemonade-server.ai that holds the user's
            custom changes).
        lemonade_rebase_branch: Branch name within the Fork that is
            rebased onto Upstream `main`.
        compose_file: Path to the docker-compose YAML the agent
            brings up in Gate C. Relative paths are interpreted
            against ``lemonade_repo_path``.
        smoke_base_url: Base URL for the Gate C smoke runner
            (e.g. ``http://localhost:13305``).
        mode: Profile mode (``"fixture"`` or ``"production"``). The
            orchestrator does not branch on this -- it documents
            operator intent only. Defaults to ``"fixture"`` for
            safety.
        llm: LLM settings (slice 013). Currently exposes a single
            ``model`` field. Defaults to ``gpt-4o-mini`` so existing
            deployments see no change unless the operator opts in.
    """

    model_config = ConfigDict(frozen=True)

    lemonade_repo_path: Path
    lemonade_rebase_branch: str
    compose_file: Path = DEFAULT_COMPOSE_FILE
    smoke_base_url: str = DEFAULT_SMOKE_BASE_URL
    mode: ProfileMode = DEFAULT_MODE
    llm: LLMConfig = LLMConfig()
    smoke: SmokeConfig = SmokeConfig()
    rocmfp4: RocmFP4Config = RocmFP4Config()
    strixhalo: StrixHaloConfig = StrixHaloConfig()


def _resolve_compose_path(repo_path: Path, raw: str) -> Path:
    """Return an absolute Path for the compose file.

    Absolute paths are taken as-is; relative paths are resolved
    against ``repo_path``.
    """
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    return (repo_path / p).resolve()


def load_config(path: Path) -> Config:
    """Load and validate config.ini at ``path``.

    Reads the two required keys -- ``lemonade.repo.path`` and
    ``lemonade.rebase.branch`` -- from the INI file. The two
    slice-010 keys (``compose.file``, ``smoke.base_url``) are
    optional and fall back to documented defaults. Raises
    ``ConfigError`` if the file is missing, unreadable, or missing a
    required key. No silent defaults for the required keys.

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

    repo_path = Path(repo_path_str).expanduser()

    # Optional keys: each has a documented default. Missing sections
    # are not an error -- only a bad value is.
    compose_file = DEFAULT_COMPOSE_FILE
    if parser.has_section("compose") and parser.has_option("compose", "file"):
        raw = parser.get("compose", "file").strip()
        if raw:
            compose_file = _resolve_compose_path(repo_path, raw)

    smoke_base_url = DEFAULT_SMOKE_BASE_URL
    if parser.has_section("smoke") and parser.has_option("smoke", "base_url"):
        raw = parser.get("smoke", "base_url").strip()
        if raw:
            smoke_base_url = raw

    # Slice 017: opt-in rocmfp4 recipe name. Absent or empty -> None.
    rocmfp4_recipe: str | None = None
    if parser.has_section("smoke") and parser.has_option("smoke", "rocmfp4_recipe"):
        raw = parser.get("smoke", "rocmfp4_recipe").strip()
        if raw:
            rocmfp4_recipe = raw

    # Slice 018: opt-in rocmfp4 staging step. Absent or empty/false
    # -> False. The operator must explicitly set
    # ``[rocmfp4] enabled = true`` in config.ini to enable it.
    rocmfp4_enabled = False
    if parser.has_section("rocmfp4") and parser.has_option("rocmfp4", "enabled"):
        raw = parser.get("rocmfp4", "enabled").strip().lower()
        if raw in ("true", "1", "yes", "on"):
            rocmfp4_enabled = True

    # StrixHalo image-refresh step. Absent or empty/false -> False.
    strixhalo_enabled = False
    if parser.has_section("strixhalo") and parser.has_option("strixhalo", "enabled"):
        raw = parser.get("strixhalo", "enabled").strip().lower()
        if raw in ("true", "1", "yes", "on"):
            strixhalo_enabled = True

    # Slice 012: profile mode (fixture/production). Default fixture for
    # safety. Invalid values are caught by pydantic on the next line
    # and surface as a ``ValidationError`` (which the CLI converts to
    # a ``ConfigError``-shaped message and exits 1).
    mode: ProfileMode = DEFAULT_MODE
    if parser.has_section("profile") and parser.has_option("profile", "mode"):
        raw = parser.get("profile", "mode").strip()
        if raw:
            mode = raw  # type: ignore[assignment] -- validated by pydantic below

    # Slice 013: LLM model name. Default gpt-4o-mini so existing
    # deployments see no change unless the operator opts in.
    llm_model = DEFAULT_LLM_MODEL
    llm_api_key: str | None = None
    llm_api_base: str | None = None
    llm_timeout = 600
    # Fallback model configuration. When primary model fails completely,
    # the resolver will use these settings instead.
    llm_fallback_model: str | None = None
    llm_fallback_api_key: str | None = None
    llm_fallback_api_base: str | None = None
    if parser.has_section("llm"):
        if parser.has_option("llm", "model"):
            raw = parser.get("llm", "model").strip()
            if raw:
                llm_model = raw
        if parser.has_option("llm", "api_key"):
            raw = parser.get("llm", "api_key").strip()
            if raw:
                llm_api_key = raw
        if parser.has_option("llm", "api_base"):
            raw = parser.get("llm", "api_base").strip()
            if raw:
                llm_api_base = raw
        if parser.has_option("llm", "timeout"):
            llm_timeout = parser.getint("llm", "timeout")
        if parser.has_option("llm", "fallback_model"):
            raw = parser.get("llm", "fallback_model").strip()
            if raw:
                llm_fallback_model = raw
        if parser.has_option("llm", "fallback_api_key"):
            raw = parser.get("llm", "fallback_api_key").strip()
            if raw:
                llm_fallback_api_key = raw
        if parser.has_option("llm", "fallback_api_base"):
            raw = parser.get("llm", "fallback_api_base").strip()
            if raw:
                llm_fallback_api_base = raw

    return Config(
        lemonade_repo_path=repo_path,
        lemonade_rebase_branch=branch,
        compose_file=compose_file,
        smoke_base_url=smoke_base_url,
        mode=mode,
        llm=LLMConfig(
            model=llm_model,
            api_key=llm_api_key,
            api_base=llm_api_base,
            timeout=llm_timeout,
            fallback_model=llm_fallback_model,
            fallback_api_key=llm_fallback_api_key,
            fallback_api_base=llm_fallback_api_base,
        ),
        smoke=SmokeConfig(rocmfp4_recipe=rocmfp4_recipe),
        rocmfp4=RocmFP4Config(enabled=rocmfp4_enabled),
        strixhalo=StrixHaloConfig(enabled=strixhalo_enabled),
    )
