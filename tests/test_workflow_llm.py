"""End-to-end tests for slice 013: LLM model flows Config -> ResolutionConfig.

The orchestrator must pass ``config.llm.model`` into
``ResolutionConfig.llm_model``, and the resolver must hand it to
``litellm.completion`` as ``model=...``. We assert the model string
reaches the LLM call site with the configured value (not the constant
fallback).

We also pin the ``DEFAULT_LLM_MODEL`` fallback: a caller that builds
``ResolutionConfig`` directly with ``llm_model=DEFAULT_LLM_MODEL``
(the ad-hoc / test path) still works.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from lemonade_updater.config import DEFAULT_LLM_MODEL, LLMConfig, load_config
from lemonade_updater.resolver.run import ResolutionConfig
from lemonade_updater.workflow import DEFAULT_LLM_MODEL as WF_DEFAULT_LLM_MODEL


def test_default_llm_model_constant_matches_config_default() -> None:
    """The workflow module's DEFAULT_LLM_MODEL matches the config default.

    Both must agree so a deployment with no ``[llm]`` section and an
    ad-hoc invocation with no Config both resolve to the same model.
    """
    assert WF_DEFAULT_LLM_MODEL == DEFAULT_LLM_MODEL
    assert LLMConfig().model == WF_DEFAULT_LLM_MODEL
    # Sanity: the canonical fallback is the prior hard-coded value.
    assert DEFAULT_LLM_MODEL == "gpt-4o-mini"


def test_resolution_config_can_be_built_with_default_llm_model() -> None:
    """An explicit DEFAULT_LLM_MODEL fallback still constructs cleanly.

    Per the slice spec, tests / ad-hoc callers that build
    ``ResolutionConfig`` directly should still work. This guards the
    fallback constant against accidental removal.
    """
    rc = ResolutionConfig(
        llm_model=WF_DEFAULT_LLM_MODEL,
        tool_call_budget=1,
        max_attempts=1,
    )
    assert rc.llm_model == "gpt-4o-mini"


def _run_git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True)


def _text_response(_model: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": "resolved: ok\n",
                },
                "finish_reason": "stop",
            }
        ]
    }


def test_workflow_passes_configured_llm_model_to_litellm(tmp_path: Path) -> None:
    """``run_workflow`` propagates ``config.llm.model`` to ``litellm.completion``.

    End-to-end test: a planted-conflict rebase is driven through the
    orchestrator with ``litellm.completion`` mocked. We assert the
    model string passed to ``litellm.completion`` equals
    ``config.llm.model`` (a non-default value, so we know it came from
    config, not from the constant fallback).
    """
    from lemonade_updater.workflow import run_workflow

    # --- Build a tmp git repo with a planted conflict. ---
    bare = tmp_path / "upstream.git"
    bare.mkdir()
    _run_git(bare, "init", "--quiet", "--bare", "--initial-branch=main")

    work = tmp_path / "_upstream_work"
    work.mkdir()
    _run_git(work, "init", "--quiet", "--initial-branch=main")
    _run_git(work, "config", "user.email", "fixture@example.com")
    _run_git(work, "config", "user.name", "Fixture")
    _run_git(work, "remote", "add", "origin", str(bare))
    (work / "conflict.txt").write_text("shared\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "initial upstream")
    _run_git(work, "push", "--quiet", "origin", "main")

    fork = tmp_path / "fork"
    subprocess.run(
        ["git", "clone", "--quiet", str(bare), str(fork)],
        cwd=tmp_path,
        check=True,
    )
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")
    _run_git(fork, "checkout", "--quiet", "-b", "lemonade-fork")
    (fork / "conflict.txt").write_text("fork change\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork edit")

    # Plant the upstream-side conflict.
    (work / "conflict.txt").write_text("upstream change\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream edit")
    _run_git(work, "push", "--quiet", "origin", "main")

    # --- Build the Config with a non-default model via load_config. ---
    cfg_path = tmp_path / "config.ini"
    cfg_path.write_text(
        "[lemonade.repo]\n"
        f"path = {fork}\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n"
        "[llm]\n"
        "model = anthropic/claude-3-5-sonnet\n",
        encoding="utf-8",
    )
    config = load_config(cfg_path)
    assert config.llm.model == "anthropic/claude-3-5-sonnet"

    # --- Mock litellm.completion to capture model kwarg. ---
    captured: list[dict[str, Any]] = []

    def _capturing(*_a: Any, **kw: Any) -> dict[str, Any]:
        captured.append(kw)
        return _text_response(kw.get("model", ""))

    # --- Mock subprocess.run so docker commands succeed and git passes through. ---
    real_run = subprocess.run

    def _passthrough(cmd: list[str], *a: Any, **kw: Any) -> Any:
        if cmd[:1] == ["docker"]:
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
        # Call the REAL subprocess.run (unpatched) so we don't recurse.
        return cast(Any, real_run(cmd, *a, **kw))  # noqa: S603 -- controlled passthrough

    db_path = tmp_path / "state.db"

    with (
        patch("litellm.completion", side_effect=_capturing),
        patch("subprocess.run", side_effect=_passthrough),
    ):
        outcome = run_workflow(config, db_path)

    # LLM was called at least once with our non-default model string.
    assert captured, "litellm.completion was never invoked"
    model_args = {c.get("model") for c in captured}
    assert (
        "anthropic/claude-3-5-sonnet" in model_args
    ), f"configured model did not reach litellm.completion; got {model_args}"
    # The configured value is the ONLY model seen (no fallback leakage).
    assert "gpt-4o-mini" not in model_args
    # Orchestrator recorded a row regardless of gate pass/fail.
    assert outcome.outcome in {"success", "failed"}
