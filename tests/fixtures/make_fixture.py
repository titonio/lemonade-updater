"""make_fixture.py — produce a self-contained lemonade fixture on demand.

Slice 003 of the lemonade-updater agent.

The fixture is a depth=1 clone of https://github.com/lemonade-sdk/lemonade
(or any URL passed via ``--upstream-url``) with:
- ``main`` at upstream HEAD.
- A local-only ``lemonade-fork`` branch carrying 3-5 synthetic commits,
  each tagged with a conflict archetype (``fixture: <archetype>`` in the
  commit message) so tests can target them deterministically.
- A ``.lemonade-fixture/state.json`` recording the upstream SHA and the
  planted commit SHAs so the fixture is identified by content, not
  timestamp.

Usage::

    uv run python tests/fixtures/make_fixture.py /tmp/lemonade-fixture
    uv run python tests/fixtures/make_fixture.py /tmp/lemonade-fixture --clean

The fixture lives under ``fixtures/lemonade/`` (which is gitignored) when
called from the project root, but the script accepts an explicit target
path so tests can use ``tmp_path``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# Public constants ----------------------------------------------------------------

REAL_UPSTREAM_URL = "https://github.com/lemonade-sdk/lemonade"
FORK_BRANCH = "lemonade-fork"
STATE_DIRNAME = ".lemonade-fixture"
STATE_FILENAME = "state.json"

# Build-system files the planted commits touch. Kept narrow so the
# conflict surface is bounded.
BUILD_FILES = ("Dockerfile", "docker-compose.yml", "CMakeLists.txt", "setup.sh")


# Archetype registry --------------------------------------------------------------
#
# Each archetype plants exactly ONE commit on the fork branch. The commit
# message contains "fixture: <archetype>" so tests can locate it via
# ``git log --grep``.


@dataclass(frozen=True)
class Archetype:
    """Description of one synthetic planted commit."""

    tag: str  # machine name, used in commit message ("fixture: <tag>")
    title: str  # human-readable summary
    # Build files this archetype touches.
    files: tuple[str, ...]


# Five canonical archetypes from the PRD. We plant all 5 for full coverage.
ARCHETYPES: tuple[Archetype, ...] = (
    Archetype(
        tag="textual-overlap",
        title="textual-overlap: both sides tweak the same Dockerfile line",
        files=("Dockerfile",),
    ),
    Archetype(
        tag="rename",
        title="rename: fork renames a CMake target",
        files=("CMakeLists.txt",),
    ),
    Archetype(
        tag="delete-vs-modify",
        title="delete-vs-modify: fork modifies a Dockerfile section",
        files=("Dockerfile",),
    ),
    Archetype(
        tag="add-vs-add",
        title="add-vs-add: fork appends a dependency block to setup.sh",
        files=("setup.sh",),
    ),
    Archetype(
        tag="build-flag-change",
        title="build-flag-change: fork flips a CMake flag",
        files=("CMakeLists.txt",),
    ),
)


# Subprocess helpers --------------------------------------------------------------
def _run(
    cmd: list[str],
    cwd: Path,
    *,
    check: bool = True,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``cmd`` in ``cwd`` and return the CompletedProcess.

    ``extra_env`` is merged into the inherited environment so we can pass
    deterministic ``GIT_AUTHOR_DATE`` / ``GIT_COMMITTER_DATE`` to make
    planted commit SHAs reproducible.
    """
    env = None
    if extra_env:
        env = os.environ.copy()
        env.update(extra_env)
    return subprocess.run(  # noqa: S603 -- controlled git calls
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=check,
        env=env,
    )


def _git(
    repo: Path,
    *args: str,
    check: bool = True,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``git <args>`` in ``repo``."""
    return _run(["git", *args], cwd=repo, check=check, extra_env=extra_env)


# Per-archetype mutation functions ------------------------------------------------
#
# Each function edits one or more build files in-place in the working tree
# and is called inside the context of a fresh commit. They must leave the
# tree in a state that is "fork-side" — i.e. the kind of change a real
# custom fork would make — so that when an upstream change lands, the
# resulting rebase produces the expected conflict archetype.


def _mutate_textual_overlap(target: Path) -> None:
    """Edit a line of Dockerfile that upstream is expected to edit too.

    We append a fork-tagged comment to the first ``FROM`` line. When
    upstream also touches that line (or a neighbouring one), the rebase
    will produce a textual conflict. If the upstream Dockerfile doesn't
    contain the expected anchor, we append a uniquely-tagged line so the
    commit is never empty.
    """
    path = target / "Dockerfile"
    text = path.read_text(encoding="utf-8")
    if "fork-custom-textual-overlap" in text:
        return  # already mutated; keep idempotent
    lines = text.splitlines()
    for idx, ln in enumerate(lines):
        if ln.lstrip().startswith("FROM "):
            lines[idx] = f"{ln}  # fork-custom-textual-overlap"
            text = "\n".join(lines) + "\n"
            break
    else:
        # Anchor missing; append a clearly-tagged block.
        text = text.rstrip("\n") + "\n# fork-custom-textual-overlap sentinel\n"
    path.write_text(text, encoding="utf-8")


def _mutate_rename(target: Path) -> None:
    """Rename a different CMake target than the one upstream will rename.

    We append a new ``add_executable`` target with a fork-specific name
    so the rebase produces a rename/add-vs-add collision even when the
    upstream CMakeLists.txt uses an unfamiliar structure.
    """
    path = target / "CMakeLists.txt"
    text = path.read_text(encoding="utf-8")
    if "fork_renamed_target" in text:
        return  # idempotent
    # If there's an existing add_executable we don't recognize, leave it
    # alone and just append our fork-side target.
    text = text.rstrip("\n") + (
        "\n# fork-rename archetype\nadd_executable(fork_renamed_target src/fork.cpp)\n"
    )
    path.write_text(text, encoding="utf-8")


def _mutate_delete_vs_modify(target: Path) -> None:
    """Modify a Dockerfile section that upstream is expected to delete.

    We tweak an existing ``RUN`` line in place (changing ``apt-get update``
    to ``apt-get update && apt-get upgrade``). If upstream removes the
    ``RUN`` block entirely, the rebase will flag a delete-vs-modify
    conflict. If we can't find any ``RUN`` line, we append a
    fork-tagged block so the commit is never empty.
    """
    path = target / "Dockerfile"
    text = path.read_text(encoding="utf-8")
    if "fork-delete-vs-modify" in text:
        return  # idempotent
    lines = text.splitlines()
    for idx, ln in enumerate(lines):
        if ln.lstrip().startswith("RUN ") and "apt-get update" in ln:
            lines[idx] = f"{ln} && apt-get upgrade -y  # fork-delete-vs-modify"
            text = "\n".join(lines) + "\n"
            break
    else:
        text = text.rstrip("\n") + "\n# fork-delete-vs-modify sentinel\n"
    path.write_text(text, encoding="utf-8")


def _mutate_add_vs_add(target: Path) -> None:
    """Append a new dependency block to setup.sh.

    When upstream also appends a (different) block at the end, the rebase
    will produce an add-vs-add conflict.
    """
    path = target / "setup.sh"
    text = path.read_text(encoding="utf-8")
    if "fork-only-deps" not in text:
        block = "\n# --- fork-only-deps ---\napt-get install -y python3-pip\n"
        text = text.rstrip("\n") + block
    path.write_text(text, encoding="utf-8")


def _mutate_build_flag_change(target: Path) -> None:
    """Flip a CMake flag in the opposite direction of upstream.

    We toggle the first ``set(...CACHE BOOL ...)`` option we find. If the
    upstream CMakeLists.txt uses no cache booleans, we append a
    fork-tagged one so the commit is never empty.
    """
    path = target / "CMakeLists.txt"
    text = path.read_text(encoding="utf-8")
    if "fork-build-flag-change" in text:
        return  # idempotent

    pattern = re.compile(r"set\((\w+)\s+(ON|OFF)(\s+CACHE[^)]*)\)", re.IGNORECASE)
    match = pattern.search(text)
    if match is not None:
        name, current, cache_clause = match.groups()
        new_value = "OFF" if current.upper() == "ON" else "ON"
        replacement = f"set({name} {new_value}{cache_clause}  # fork-build-flag-change)"
        text = text[: match.start()] + replacement + text[match.end() :]
    else:
        text = text.rstrip("\n") + (
            "\n# fork-build-flag-change archetype\n"
            'set(LEMONADE_FORK_FLAG ON CACHE BOOL "Fork-added flag")\n'
        )
    path.write_text(text, encoding="utf-8")


# Map archetype tag -> mutator.
MUTATORS = {
    "textual-overlap": _mutate_textual_overlap,
    "rename": _mutate_rename,
    "delete-vs-modify": _mutate_delete_vs_modify,
    "add-vs-add": _mutate_add_vs_add,
    "build-flag-change": _mutate_build_flag_change,
}


# Top-level orchestration --------------------------------------------------------


def _ensure_clean_target(target: Path, clean: bool) -> None:
    """If ``clean`` is true, wipe ``target`` before cloning.

    Otherwise raise if ``target`` is non-empty (refuse to clobber).
    """
    if clean:
        if target.exists():
            import shutil

            shutil.rmtree(target)
        return
    if target.exists() and any(target.iterdir()):
        raise SystemExit(f"target {target} is non-empty; pass --clean to wipe it first")


def _clone_upstream(target: Path, upstream_url: str) -> None:
    """Depth-1 clone of ``upstream_url`` into ``target``."""
    target.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            "git",
            "clone",
            "--depth=1",
            "--branch=main",
            upstream_url,
            str(target),
        ],
        cwd=target.parent,
    )


def _record_state(target: Path, planted: list[dict[str, str]], upstream_sha: str) -> None:
    """Write .lemonade-fixture/state.json with the recorded SHAs."""
    state_dir = target / STATE_DIRNAME
    state_dir.mkdir(exist_ok=True)
    payload = {
        "upstream_sha": upstream_sha,
        "fork_branch": FORK_BRANCH,
        "planted_commits": planted,
        "created_at": datetime.now(UTC).isoformat(),
        "schema_version": 1,
    }
    (state_dir / STATE_FILENAME).write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _stable_date_for_upstream(upstream_sha: str, offset_seconds: int) -> str:
    """Return a stable ISO-8601 commit timestamp for a given upstream SHA.

    The base date is fixed (2026-01-01T00:00:00Z) and we offset by a value
    derived from the upstream SHA + the archetype index. This makes
    planted commit SHAs reproducible across runs while still varying
    across archetypes and across upstream bumps.
    """
    # Use the first 8 hex chars of upstream_sha as a 32-bit unsigned int
    # for a deterministic-but-non-zero offset contribution.
    hex_prefix = upstream_sha[:8]
    sha_offset = int(hex_prefix, 16) % 86400  # wrap into one day
    base = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    delta = offset_seconds + sha_offset
    return base.fromtimestamp(base.timestamp() + delta, tz=UTC).isoformat()


def _plant_commits(target: Path) -> tuple[list[dict[str, str]], str]:
    """Plant one commit per archetype on ``lemonade-fork`` and return
    ``(planted_records, upstream_sha)``.

    Each planted commit uses a deterministic author/committer date
    derived from ``upstream_sha`` so the resulting commit SHAs are
    reproducible across runs (the spec asks for ``state.json`` to be
    byte-equal modulo timestamp, which it will be after we strip
    ``created_at``).
    """
    # Set local git identity so the commits work in CI too.
    _git(target, "config", "user.email", "fixture@example.com")
    _git(target, "config", "user.name", "lemonade-fixture")

    # Create the fork branch off the current HEAD (= upstream HEAD).
    _git(target, "checkout", "--quiet", "-b", FORK_BRANCH)

    upstream_sha = _git(target, "rev-parse", "HEAD").stdout.strip()

    planted: list[dict[str, str]] = []
    for index, arch in enumerate(ARCHETYPES):
        # Apply this archetype's mutation to the working tree.
        MUTATORS[arch.tag](target)

        # Stage exactly the files this archetype owns. (Planting must
        # not stage leftovers from a previous archetype.)
        _git(target, "add", "--", *arch.files)

        # Commit. The archetype tag is part of the subject so
        # ``git log --grep="fixture: <tag>"`` finds it deterministically.
        subject = f"fixture: {arch.tag}"
        body = arch.title
        # Each archetype gets a 60-second deterministic offset so its
        # commit is a strict descendant of the previous one.
        commit_date = _stable_date_for_upstream(upstream_sha, offset_seconds=60 * (index + 1))
        commit_env = {
            "GIT_AUTHOR_DATE": commit_date,
            "GIT_COMMITTER_DATE": commit_date,
        }
        _git(
            target,
            "commit",
            "--quiet",
            "-m",
            subject,
            "-m",
            body,
            extra_env=commit_env,
        )
        sha = _git(target, "rev-parse", "HEAD").stdout.strip()
        planted.append({"tag": arch.tag, "sha": sha, "title": arch.title})

    return planted, upstream_sha


def make_fixture(
    target: str | Path,
    *,
    upstream_url: str = REAL_UPSTREAM_URL,
    clean: bool = False,
) -> Path:
    """Build the lemonade fixture at ``target``. Returns the resolved target path."""
    target_path = Path(target).resolve()
    _ensure_clean_target(target_path, clean=clean)
    _clone_upstream(target_path, upstream_url)
    planted, upstream_sha = _plant_commits(target_path)
    _record_state(target_path, planted=planted, upstream_sha=upstream_sha)
    # Switch the working tree back to main so casual `ls` is unsurprising.
    _git(target_path, "checkout", "--quiet", "main")
    return target_path


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the lemonade-updater test fixture.",
    )
    parser.add_argument(
        "target",
        help="Directory to create the fixture in. Wiped first if --clean is set.",
    )
    parser.add_argument(
        "--upstream-url",
        default=REAL_UPSTREAM_URL,
        help=f"Upstream URL to clone (default: {REAL_UPSTREAM_URL}).",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Wipe the target directory before creating the fixture.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    target = make_fixture(
        args.target,
        upstream_url=args.upstream_url,
        clean=args.clean,
    )
    print(f"fixture created at {target}")  # noqa: T201 -- CLI output
    return 0


if __name__ == "__main__":
    sys.exit(main())
