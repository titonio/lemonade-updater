# 0002 — Single mutable `lemonade:current` image tag, retag on rollback

**Status:** accepted (2026-06-20)

## Context

The lemonade-updater agent builds a Docker image from the upstream Dockerfile
and runs it via a fork-owned `docker-compose.yml`. We need an image-tagging
strategy that supports automated rollback when smoke tests fail.

## Decision

The agent tags every successful build as `lemonade:<git-sha>` for retention,
but the `docker-compose.yml` always references the single mutable tag
`lemonade:current`. Rollback is `docker tag lemonade:<prev-sha> lemonade:current && docker compose up -d`.
A retention rule keeps the last 5 successful `<git-sha>` images and prunes
older ones on each successful deploy.

## Considered Options

- **Versioned tags only, mutate `image:` in compose file on each deploy.**
  Rejected: the compose file becomes an artifact the agent edits, creating a
  new failure mode (half-rewritten compose file mid-deploy). Reverting the
  compose file on failure is also a separate rollback path that has to be
  kept in sync.
- **Versioned tags + a `current` symlink at the registry level.** Rejected:
  depends on registry features we don't need to depend on, and adds a layer
  that complicates `docker compose up` semantics.
- **No versioned tags at all — just keep `lemonade:current`.** Rejected:
  rollback becomes impossible if Docker's image-prune ever removes the
  previous image.

## Consequences

- The compose file is never modified by the agent. It is a static artifact
  checked into the fork.
- Rollback is a one-line docker operation. No compose-file rewrites, no
  registry gymnastics.
- The retention policy (`keep last 5`) bounds disk usage. The cap is a
  knob; ADR-worthy if it changes.
- `lemonade:current` always points at the last *successful* deploy, not
  the last build attempt. A failed build never overwrites the tag.