# 0001 — No shell execution during conflict resolution

**Status:** accepted (2026-06-20)

## Context

The lemonade-updater agent resolves rebase conflicts by invoking an LLM with
read-only tools over a frozen working copy (`read_file`, `list_dir`, `grep`,
`git_log`, `git_diff`, `git_blame`). The LLM emits resolved file contents; the
agent writes those contents back. There is no generic `run_command` or shell
tool available to the LLM during the resolution phase.

## Decision

The LLM resolver must never receive a generic shell-execution tool. Its only
tools are the read-only inspection tools listed above.

## Considered Options

- **Allow `run_command` so the LLM can run tests, look at error output, or
  invoke `cmake` to verify its own edits.** Rejected: the resolver runs against
  a mid-rebase working copy where arbitrary shell access can wipe state,
  exfiltrate git history, or trigger side effects on the host. The two-stage
  build pipeline (host build after resolution, full docker build only on gate
  pass) gives us build verification without exposing the shell to the LLM.
- **Allow shell access scoped to a small whitelist (`cmake --build`,
  `git status`).** Rejected: scoping LLMs is brittle (prompt injection can
  trick it into assembling whitelisted commands in unsafe ways), and the
  whitelist would have to grow with every new tool we wanted to add. The
  read-only inspection set covers the realistic information needs.

## Consequences

- The resolver cannot self-verify by running the build. The agent does that
  externally after the resolver exits (Gate A in the verification chain).
- If a conflict type emerges that genuinely requires shell to resolve
  (e.g. running a one-off codegen step), we add a specific named tool — not
  a generic shell — through a new ADR. The default stays closed.
- This ADR is load-bearing for the safety posture. Future contributors who
  propose adding a `run_command` tool must override this ADR explicitly,
  not bypass it.