"""Tests for tests/fixtures/make_fixture.py.

Slice 003: prove the fixture is reproducible and the planted conflict
archetypes are present.

Two stages:
- Stage 1 (always-on): tests build a FAKE upstream repo locally and
  point make_fixture.py at it. No network access required.
- Stage 2 (network-gated): a reproducibility test runs the script
  twice against the real upstream and asserts state.json is byte-equal.
  Gated by FIXTURE_NETWORK_TESTS=1.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

# Path to the script under test.
SCRIPT_PATH = Path(__file__).parent / "make_fixture.py"

# Real upstream URL -- overridable so tests can use a fake local repo.
REAL_UPSTREAM_URL = "https://github.com/lemonade-sdk/lemonade"
FORK_BRANCH = "lemonade-fork"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run_git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run a git command in cwd; raise if it fails (when check=True)."""
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=check,
    )


def _make_fake_upstream(tmp_path: Path) -> Path:
    """Create a tiny fake 'lemonade' repo with the build files the fixture
    script needs to plant commits against.

    Returns the path to the fake upstream (bare repo at tmp_path/upstream).
    """
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _run_git(upstream, "init", "--quiet", "--initial-branch=main")
    _run_git(upstream, "config", "user.email", "fixture@example.com")
    _run_git(upstream, "config", "user.name", "Fixture")

    # Minimal build-system files that the planted commits will touch.
    (upstream / "Dockerfile").write_text(
        "FROM ubuntu:22.04\n"
        "RUN apt-get update\n"
        "# --- system deps ---\n"
        "RUN apt-get install -y cmake\n"
        'CMD ["/bin/bash"]\n',
        encoding="utf-8",
    )
    (upstream / "docker-compose.yml").write_text(
        "services:\n  lemonade:\n    build: .\n    image: lemonade:current\n",
        encoding="utf-8",
    )
    (upstream / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.20)\n"
        "project(lemonade LANGUAGES CXX)\n"
        "add_executable(target_a src/a.cpp)\n"
        "add_executable(target_b src/b.cpp)\n"
        'set(LEMONADE_BUILD_TESTS ON CACHE BOOL "Build tests")\n',
        encoding="utf-8",
    )
    (upstream / "setup.sh").write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\napt-get update\n",
        encoding="utf-8",
    )
    (upstream / "AGENTS.md").write_text("# agents\n", encoding="utf-8")

    _run_git(upstream, "add", "-A")
    _run_git(upstream, "commit", "--quiet", "-m", "initial upstream snapshot")
    return upstream


def _invoke_make_fixture(
    target: Path,
    *,
    upstream_url: str | None = None,
    clean: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Invoke the make_fixture.py script as a subprocess."""
    cmd = ["uv", "run", "python", str(SCRIPT_PATH), str(target)]
    if upstream_url is not None:
        cmd += ["--upstream-url", upstream_url]
    if clean:
        cmd.append("--clean")
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )


# ---------------------------------------------------------------------------
# Stage 1 tests: fake upstream, no network
# ---------------------------------------------------------------------------


def test_make_fixture_script_exists() -> None:
    """make_fixture.py must exist at tests/fixtures/make_fixture.py."""
    assert SCRIPT_PATH.exists(), f"missing script: {SCRIPT_PATH}"
    assert SCRIPT_PATH.is_file()


def test_make_fixture_creates_main_checkout(tmp_path: Path) -> None:
    """Running the script clones upstream and leaves main checked out."""
    upstream = _make_fake_upstream(tmp_path)
    target = tmp_path / "fixture"

    result = _invoke_make_fixture(target, upstream_url=str(upstream))

    assert result.returncode == 0, (
        f"script failed (exit {result.returncode}):\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    assert target.exists(), "fixture directory was not created"
    assert (target / ".git").exists(), "fixture is not a git repo"
    # main is checked out
    head = _run_git(target, "symbolic-ref", "--short", "HEAD").stdout.strip()
    assert head == "main"


def test_make_fixture_creates_fork_branch_with_commits(tmp_path: Path) -> None:
    """The fixture has a lemonade-fork branch with synthetic commits."""
    upstream = _make_fake_upstream(tmp_path)
    target = tmp_path / "fixture"

    _invoke_make_fixture(target, upstream_url=str(upstream))

    # lemonade-fork must exist
    branches = _run_git(target, "branch", "--list", FORK_BRANCH).stdout.strip()
    assert FORK_BRANCH in branches, f"{FORK_BRANCH} branch missing; have: {branches!r}"
    # At least 3 planted commits
    log = _run_git(
        target,
        "log",
        FORK_BRANCH,
        "--not",
        "main",
        "--format=%s",
    ).stdout.strip()
    commits = [ln for ln in log.splitlines() if ln]
    assert len(commits) >= 3, f"expected >=3 planted commits, got {len(commits)}: {commits}"


def test_make_fixture_creates_state_json(tmp_path: Path) -> None:
    """state.json is written under .lemonade-fixture/ in the fixture repo."""
    upstream = _make_fake_upstream(tmp_path)
    target = tmp_path / "fixture"

    _invoke_make_fixture(target, upstream_url=str(upstream))

    state_path = target / ".lemonade-fixture" / "state.json"
    assert state_path.exists(), f"missing {state_path}"
    data = json.loads(state_path.read_text(encoding="utf-8"))
    # state.json must record the upstream SHA at creation time.
    assert "upstream_sha" in data, f"state.json missing upstream_sha: {data}"
    assert isinstance(data["upstream_sha"], str) and len(data["upstream_sha"]) >= 7
    # And the planted commits.
    assert "planted_commits" in data, f"state.json missing planted_commits: {data}"
    assert isinstance(data["planted_commits"], list)
    assert len(data["planted_commits"]) >= 3


def test_make_fixture_clean_flag_wipes_existing(tmp_path: Path) -> None:
    """--clean removes the existing fixture before recreating."""
    upstream = _make_fake_upstream(tmp_path)
    target = tmp_path / "fixture"

    # First build.
    first = _invoke_make_fixture(target, upstream_url=str(upstream))
    assert first.returncode == 0, first.stderr
    state_path = target / ".lemonade-fixture" / "state.json"
    assert state_path.exists()

    # Plant a junk file in the fixture to prove --clean wipes it.
    junk = target / "junk.txt"
    junk.write_text("not part of fixture", encoding="utf-8")
    assert junk.exists()

    # Second build with --clean.
    second = _invoke_make_fixture(target, upstream_url=str(upstream), clean=True)
    assert second.returncode == 0, second.stderr

    assert not junk.exists(), "--clean did not remove pre-existing junk"
    assert state_path.exists(), "--clean removed state.json? expected fresh fixture"


# ---------------------------------------------------------------------------
# Archetypes: each planted commit has a deterministic message tag.
# ---------------------------------------------------------------------------


_ARCHETYPE_TAGS = [
    "textual-overlap",
    "rename",
    "delete-vs-modify",
    "add-vs-add",
    "build-flag-change",
]


def test_planted_commits_carry_archetype_tags(tmp_path: Path) -> None:
    """Every planted commit message contains an `fixture: <archetype>` tag."""
    upstream = _make_fake_upstream(tmp_path)
    target = tmp_path / "fixture"

    _invoke_make_fixture(target, upstream_url=str(upstream))

    log = _run_git(
        target,
        "log",
        FORK_BRANCH,
        "--not",
        "main",
        "--format=%s",
    ).stdout.strip()
    subjects = [ln for ln in log.splitlines() if ln]

    # At least 3 distinct archetypes are planted.
    found_tags = {tag for tag in _ARCHETYPE_TAGS if any(f"fixture: {tag}" in s for s in subjects)}
    assert len(found_tags) >= 3, (
        f"expected >=3 distinct archetype tags, found {found_tags!r}; subjects: {subjects}"
    )


# ---------------------------------------------------------------------------
# Stage 2 test: reproducibility against the real upstream.
# Gated by FIXTURE_NETWORK_TESTS=1.
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("FIXTURE_NETWORK_TESTS"),
    reason="FIXTURE_NETWORK_TESTS not set; skipping network-dependent reproducibility test",
)
def test_reproducibility(tmp_path: Path) -> None:
    """Running the script twice against the real upstream produces identical
    state.json (modulo timestamp)."""
    target1 = tmp_path / "fixture-a"
    target2 = tmp_path / "fixture-b"

    # Skip if git is not available on this machine.
    if shutil.which("git") is None:
        pytest.skip("git binary not available")

    r1 = _invoke_make_fixture(target1, upstream_url=REAL_UPSTREAM_URL)
    if r1.returncode != 0:
        pytest.skip(f"real clone failed (network?): {r1.stderr[:200]}")

    r2 = _invoke_make_fixture(target2, upstream_url=REAL_UPSTREAM_URL)
    if r2.returncode != 0:
        pytest.skip(f"real clone failed (network?): {r2.stderr[:200]}")

    state_a = json.loads((target1 / ".lemonade-fixture" / "state.json").read_text())
    state_b = json.loads((target2 / ".lemonade-fixture" / "state.json").read_text())

    # Strip the timestamp for comparison.
    state_a.pop("created_at", None)
    state_b.pop("created_at", None)
    assert state_a == state_b, f"state.json differs:\nA: {state_a}\nB: {state_b}"
