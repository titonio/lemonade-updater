"""Tests for :mod:`lemonade_updater.images` (slice 009).

These tests exercise the docker-side image-tagging primitives:

- :func:`current_image_sha` -- read ``lemonade:current`` and return its
  underlying SHA.
- :func:`tag_current` -- ``docker tag lemonade:<sha> lemonade:current``.
- :func:`prune_old` -- remove all but the most recent N images.

All tests mock ``subprocess.run`` so the suite is independent of docker.
The DOCKER_GATED tests in :mod:`tests.cli.test_build` exercise the
real CLI on a docker-enabled host.
"""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from lemonade_updater import images


def _fake_completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    """Build a CompletedProcess-like object as subprocess.run would return."""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_current_image_sha_returns_underlying_sha(monkeypatch: pytest.MonkeyPatch) -> None:
    """`current_image_sha` shells out to `docker inspect lemonade:current` and
    returns the trimmed Id.

    Acceptance: returns the trimmed image Id (no leading "sha256:").
    """

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        assert cmd[:3] == ["docker", "inspect", "--format"], f"unexpected cmd: {cmd}"
        assert cmd[-1] == "lemonade:current", f"unexpected target tag: {cmd}"
        return _fake_completed(returncode=0, stdout="sha256:abc1234def\n")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert images.current_image_sha() == "sha256:abc1234def"


def test_current_image_sha_returns_none_when_not_tagged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`current_image_sha` returns None when `docker inspect` exits non-zero."""

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        return _fake_completed(returncode=1, stderr="Error: No such image: lemonade:current\n")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert images.current_image_sha() is None


def test_tag_current_calls_docker_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    """`tag_current(sha)` shells out to `docker tag lemonade:<sha> lemonade:current`."""

    calls: list[list[str]] = []

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _fake_completed(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    images.tag_current("abc1234")

    assert calls == [["docker", "tag", "lemonade:abc1234", "lemonade:current"]]


def test_prune_old_keeps_last_5(monkeypatch: pytest.MonkeyPatch) -> None:
    """`prune_old(keep_last_n=5)` keeps the 5 most recent and removes the rest.

    "Most recent" is determined by `docker inspect` Created timestamp,
    not by tag lex order. With 7 images present, exactly 2 `docker rmi`
    calls fire.
    """
    rm_calls: list[list[str]] = []

    # Seven images, listed in arbitrary order.
    tags = [f"lemonade:img{i}" for i in range(7)]
    images_stdout = "\n".join(tags) + "\n"
    # Each image has a distinct Created timestamp; img6 is newest, img0 oldest.
    created_for = {f"lemonade:img{i}": f"2026-06-{20 + i:02d}T00:00:00Z" for i in range(7)}

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        if cmd[:1] != ["docker"]:
            return _fake_completed(returncode=1, stderr="unexpected")
        if cmd[1] == "images":
            return _fake_completed(returncode=0, stdout=images_stdout)
        if cmd[1] == "inspect":
            tag = cmd[-1]
            return _fake_completed(returncode=0, stdout=created_for[tag])
        if cmd[1] == "rmi":
            rm_calls.append(cmd)
            return _fake_completed(returncode=0)
        return _fake_completed(returncode=1, stderr=f"unexpected cmd: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    images.prune_old(keep_last_n=5)

    # Exactly 2 images should be removed (img0 + img1, the two oldest).
    assert len(rm_calls) == 2, f"expected 2 rmi calls, got {rm_calls}"
    removed = {c[2] for c in rm_calls}
    assert removed == {"lemonade:img0", "lemonade:img1"}, f"unexpected removed set: {removed}"


def test_prune_old_noop_when_fewer_than_n(monkeypatch: pytest.MonkeyPatch) -> None:
    """`prune_old` is a no-op when fewer than `keep_last_n` images are present."""

    rm_calls: list[list[str]] = []

    tags = [f"lemonade:img{i}" for i in range(3)]
    images_stdout = "\n".join(tags) + "\n"

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        if cmd[:1] != ["docker"]:
            return _fake_completed(returncode=1, stderr="unexpected")
        if cmd[1] == "images":
            return _fake_completed(returncode=0, stdout=images_stdout)
        if cmd[1] == "inspect":
            return _fake_completed(returncode=0, stdout="2026-06-20T00:00:00Z")
        if cmd[1] == "rmi":
            rm_calls.append(cmd)
            return _fake_completed(returncode=0)
        return _fake_completed(returncode=1, stderr=f"unexpected cmd: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    images.prune_old(keep_last_n=5)

    assert rm_calls == []
