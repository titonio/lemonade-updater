---
date: 2026-07-13
sequence: 024
slug: rocmfp4-version-string-scheme-scope
status: open
wayfinder: grilling
parent: 2026-07-13-020-rocmfp4-local-clone-wayfinder-map
assignee:
blocked_by: []
---

# rocmfp4 version-string scheme — in scope or out?

## Question

`build-and-stage.sh` writes `contrib/rocmfp4/version.txt` from `--version VER`
(default hardcoded `b1293`), and the auto-bump reads that value into
`backend_versions.json` `llamacpp-rocmfp4.rocm` and authors
`chore(rocmfp4): bump to <version>`. When upstream rocmfp4 moves but the
version string stays `b1293`, the bump commit is a no-op ("nothing to
commit") **even though the staged binary changed** — so the lemonade fork
records no change for a real backend update.

Is changing the version scheme to be SHA-derived (e.g. the agent passes
`--version <short-sha>` of the fetched rocmfp4 HEAD) **in scope** for this
effort, or is it a separate pre-existing issue?

- **In scope**: the agent passes `--version <short-sha>` so the bump commit is
  meaningful and no-op detection is accurate. Makes the "inclusion on
  lemonade" leg (the third thing the user asked for) actually correct under
  `--use-local`.
- **Out of scope**: keep `b1293`; the no-op-bump behavior is a pre-existing
  issue unrelated to the local-clone expansion. (Record it in the map's
  Out-of-scope section and file a separate effort later.)

**Recommendation:** in scope. The version string is load-bearing for the
auto-bump to reflect rocmfp4 changes; without it, "inclusion on lemonade" is
only partially working. Whether a SHA-derived string is viable depends on what
the Dockerfile's `install_from_github()` consistency check accepts — see the
*install_from_github consistency check + version format* research ticket; that
research should land before this ticket's answer is acted on, but the
scope-boundary call itself can be made now.
