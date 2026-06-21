# Always-fresh ROCmFP4 backend

The updater deploys with always-fresh semantics for the ROCmFP4 backend:
every Run pulls the current `mtp-rocmfp4-strix` HEAD from
`charlie12345/rocmfp4-llama`, regardless of what `backend_versions.json`
currently says. Zero operator review of upstream rocmfp4 commits.

The safety model is therefore:

- **(a)** Gate B catches image-level breakage via `binary_sanity`
  (`docker run --rm lemonade:<sha> lemond --help`).
- **(b)** The optional rocmfp4 smoke (gated on
  `rocmfp4_sha_after != rocmfp4_sha_before`, enabled by
  `[smoke] rocmfp4_recipe = <name>` in `config.ini`) catches
  inference-level breakage.
- **(c)** The last 5 `lemonade:<sha>` tags plus
  `refs/lemonade-updater/backup-<ts>` enable Rollback if (a) or (b) miss
  the breakage.

Considered alternatives:

- **(a)** Operator-pinned version, no auto-pull (rejected: defeats the
  "set and forget" cron property — the whole point of the updater is
  to keep the container current without operator intervention).
- **(b)** Auto-pull but operator-pinned version string with explicit
  bump step (rejected: operator must remember to bump after every
  upstream change; in practice this becomes "I forgot for three weeks
  and now my container is three weeks stale").
- **(c)** Auto-pull + auto-bump + opt-in smoke (accepted).