---
date: 2026-06-20
sequence: 013
slug: configurable-llm-model
status: implemented
parent: 2026-06-20-001-lemonade-updater-prd
implemented_by_commit: e639021
---

# Configurable LLM model via config.ini

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

Plumb the LLM model name from `config.ini` into the orchestrator so the operator can switch providers (OpenAI, Anthropic, Minimax, local models served via Ollama, etc.) without editing code.

Today the model is a hard-coded constant `DEFAULT_LLM_MODEL = "gpt-4o-mini"` in
`src/lemonade_updater/workflow.py:80`. The subagent's intent (per the comment
above that line) was to make it config-driven, but the wiring was never
finished. Slice 013 closes that gap.

The change is small but it crosses three seams:

1. **`config.ini.example`** gains an `[llm]` section with a `model` key.
2. **`src/lemonade_updater/config.py`** gains an `LLMConfig` Pydantic model
   with a `model: str` field. The top-level `Config` adds `llm: LLMConfig`.
3. **`src/lemonade_updater/workflow.py`** reads `config.llm.model` instead
   of `DEFAULT_LLM_MODEL` and passes it through to `ResolutionConfig`.
   `DEFAULT_LLM_MODEL` is kept as a fallback when no config is provided
   (e.g. for tests or ad-hoc invocations).

A completed slice is demoable by:

1. Editing `config.ini` to set `model = minimax/minimax-M3`.
2. Running `uv run lemonade-updater --config /path/to/config.ini run`.
3. Observing that `litellm.completion` is called with the configured model
   (verified by patching `litellm.completion` in a test).

## Acceptance criteria

- [ ] `config.ini.example` has an `[llm]` section with `model = <name>`.
- [ ] `LLMConfig` Pydantic model exists in `config.py` with a `model: str` field.
- [ ] Top-level `Config` Pydantic model has an `llm: LLMConfig` field that loads from the `[llm]` section.
- [ ] `workflow.py` reads `config.llm.model` and passes it to `ResolutionConfig.llm_model`.
- [ ] `DEFAULT_LLM_MODEL` is kept as a fallback constant used only when no `Config` is supplied (so existing tests and slice-011 path still work).
- [ ] Pyright strict passes on all touched files (no `Any` leaks from the new config field).
- [ ] pytest test confirms the configured model flows through to `litellm.completion` (mock the call and assert `model=...` argument).
- [ ] pytest test confirms the `DEFAULT_LLM_MODEL` fallback still works when no config is provided.
- [ ] `uv run ruff check src/ tests/` exits 0.
- [ ] `uv run pyright src/` exits 0.
- [ ] `uv run pre-commit run --all-files` exits 0.
- [ ] `uv run pytest tests/ -q` shows all prior + new tests passing (151 + new).

## Blocked by

None — can start immediately. This slice does not depend on any other slice
in the implementation tree. It touches code that already exists
(`config.py`, `workflow.py`, `cli.py`, `config.ini.example`) and the tests
additive to the existing test suite.