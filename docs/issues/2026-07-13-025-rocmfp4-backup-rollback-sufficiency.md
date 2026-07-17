---
date: 2026-07-13
sequence: 025
slug: rocmfp4-backup-rollback-sufficiency
status: open
wayfinder: grilling
parent: 2026-07-13-020-rocmfp4-local-clone-wayfinder-map
assignee:
blocked_by: []
---

# rocmfp4 backup/rollback sufficiency

## Question

Does the rocmfp4 side need its own Backup/Rollback, or does the existing
lemonade image rollback suffice?

- **Image rollback suffices**: the prior `lemonade:<sha>` versioned tag already
  contains the prior rocmfp4 binary (staged into `contrib/rocmfp4/` at that
  image's build time); rolling back the image restores the prior backend. The
  clone has no custom state to preserve — `reset --hard` to a prior SHA +
  rebuild reproduces any prior backend.
- **Separate rocmfp4 backup**: snapshot the clone's HEAD SHA + the staged
  `contrib/rocmfp4/` tree before each Run, so a rocmfp4-specific rollback can
  re-stage a prior backend without a full image rebuild.

**Recommendation:** image rollback suffices. The rocmfp4 clone is stateless
(tracking, zero custom commits); the deployed artifact lives in the image,
which already has the last 5 versioned tags plus `refs/lemonade-updater/
backup-<ts>` refs. A separate rocmfp4 backup adds machinery for no recovery
capability the image rollback doesn't already provide. The only nuance: a
rocmfp4-only regression that passes Gate B + the smoke would require
re-building from a prior rocmfp4 SHA — but that's `reset --hard <prior-sha> &&
build-and-stage.sh --use-local`, recoverable from `state.db`'s
`rocmfp4_sha_after` history, with no separate backup needed.
