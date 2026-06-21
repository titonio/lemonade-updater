# Auto-bump the ROCmFP4 backend every Run

Per the always-fresh deployment posture (ADR-0006), the orchestrator authors
a `chore(rocmfp4): bump to <version>` commit on the fork after every
successful ROCmFP4 staging. The commit updates
`src/cpp/resources/backend_versions.json` `llamacpp-rocmfp4.rocm` so the
Dockerfile's `install_from_github()` consistency check passes against the
staged `contrib/rocmfp4/version.txt`. Authored by the agent identity
`"lemonade-updater <lemonade-updater@localhost>"`. The commit lands on top of
the rebased branch head, *after* any LLM-resolved conflict-resolution
commits, so Rollback (restore `refs/lemonade-updater/backup-<ts>`) cleanly
removes both.

Considered alternatives:

- **(a)** Operator-pinned version in `backend_versions.json` (rejected: breaks
  always-fresh — the operator would have to remember to bump after every
  upstream rocmfp4 change).
- **(b)** Auto-bump but amend into the rebase's last commit (rejected: harder
  to audit — `git log` no longer shows the bump as a discrete event).
- **(c)** Bump `contrib/rocmfp4/` to `.gitignore` (rejected: requires operator
  pre-stage on fresh clones and creates a moving piece between clone and
  first Run).