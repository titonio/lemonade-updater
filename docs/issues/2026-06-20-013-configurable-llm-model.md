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

## Subsequent: Fallback model support

After the primary model is configurable, the next logical enhancement is
adding a fallback model. This addresses failure modes where the primary
model may fail due to connection issues, exhaustion of API credits, or
other transient or persistent failures.

### What to add

1. **`config.ini`** gains `fallback_model`, `fallback_api_key`, and
   `fallback_api_base` fields in the `[llm]` section.
2. **`LLMConfig` Pydantic model** gains three new optional fields with `None`
   defaults (`fallback_model`, `fallback_api_key`, `fallback_api_base`).
3. **`workflow.py`** passes these fields through to `ResolutionConfig` when
   constructing it from the `Config` object.
4. **`run_resolution()`** attempts primary model first, then fallback if
   configured. Fallback is only tried when primary model exhausts all
   `max_attempts` without producing a clean exit.
5. **Logging** adds INFO-level log when switching to fallback.

### Design rationale

- **Trigger condition**: Fallback is used only when ALL primary attempts
  exhaust (LlmError raised after max_attempts retries). This mirrors the
  existing retry behavior for transient errors and keeps the logic
  centralized.
- **Fallback behavior**: After fallback fails, raise LlmError immediately.\  No additional retries or chains, keeping the configuration simple and
  error reporting clear.
- **Configuration separation**: Fallback config (model, api_key, api_base)
  is independent from primary. Users may swap providers entirely for the
  fallback.
- **Config section**: Extend `[llm]` section with fallback_* fields to keep
  related settings together and avoid section proliferation.

### Acceptance criteria

- [ ] `config.ini.example` has example `fallback_model` lines.
- [ ] `LLMConfig` has fallback_* fields with `None` defaults.
- [ ] `workflow.py` passes fallback_* to `ResolutionConfig`.
- [ ] `run_resolution()` tries primary, then fallback if configured.
- [ ] INFO log emitted when falling back.
- [ ] All existing tests pass (new fields are optional).
- [ ] Pyright and linting pass.

## Blocked by

None — can start immediately. This slice does not depend on any other slice
in the implementation tree. It touches code that already exists
(`config.py`, `workflow.py`, `cli.py`, `config.ini.example`) and the tests
additive to the existing test suite.