---
date: 2026-07-13
sequence: 023
slug: rocmfp4-dirty-tree-guard-policy
status: open
wayfinder: grilling
parent: 2026-07-13-020-rocmfp4-local-clone-wayfinder-map
assignee:
blocked_by:
  - 2026-07-13-021-rocmfp4-local-clone-orchestration-and-config-shape
---

# rocmfp4 dirty-tree guard policy

## Question

The agent runs `git reset --hard origin/mtp-rocmfp4-strix` on the operator's
rocmfp4 clone each Run. Untracked files (e.g. `build-strix-rocmfp4/`) survive
`reset --hard`, but uncommitted edits to **tracked** files would be silently
destroyed. What is the guard?

- **Abort preflight if the tracked tree is dirty** (emit `rocmfp4_dirty_tree`,
  exit 1, no rollback). Safest; the operator must commit or stash first.
- **Warn + reset --hard anyway.** The tracking-clone intent means dirty tracked
  state is operator error; proceed.
- **Stash + reset --hard.** Preserve the edits in a stash the operator can
  recover later.

**Recommendation:** abort if the tracked tree is dirty. The clone's stated
purpose is to track upstream (zero custom commits — settled in
destination-naming); a dirty tracked tree means the operator is doing something
at odds with that intent, and silently destroying uncommitted work is the one
irreversible action the agent must not take. Untracked build dirs are
unaffected by `reset --hard` and need no guard. The abort is recoverable: the
operator commits/stashes, then the next cron Run proceeds.
