"""Tests for the slice 012 README "Production cutover" section.

The spec says: "Document the production cutover in the project
README: how to clone the production fork, how to point config.ini
at it, how to do a one-off dry-run before enabling the cron."

These tests pin the README so the section cannot be silently dropped.
"""

from __future__ import annotations

from pathlib import Path

README_PATH = Path(__file__).resolve().parent.parent / "README.md"


def _read() -> str:
    return README_PATH.read_text(encoding="utf-8")


def test_readme_has_production_cutover_section() -> None:
    """The README contains a top-level '## Production cutover' heading."""
    text = _read()
    assert "## Production cutover" in text, (
        "README is missing a '## Production cutover' section.\n"
        "README headings found:\n"
        + "\n".join(line for line in text.splitlines() if line.startswith("## "))
    )


def test_production_cutover_explains_how_to_clone_fork() -> None:
    """The section mentions how to clone the production fork."""
    text = _read()
    # Find the section content.
    start = text.find("## Production cutover")
    assert start >= 0
    # Find the next top-level heading.
    rest = text[start:]
    next_heading = rest.find("\n## ", len("## Production cutover"))
    section = rest if next_heading < 0 else rest[:next_heading]
    section_lower = section.lower()
    assert (
        "clone" in section_lower
    ), f"Production cutover section should mention cloning the fork; got:\n{section}"


def test_production_cutover_explains_config_ini_pointer() -> None:
    """The section explains how to point config.ini at the production fork."""
    text = _read()
    start = text.find("## Production cutover")
    rest = text[start:]
    next_heading = rest.find("\n## ", len("## Production cutover"))
    section = rest if next_heading < 0 else rest[:next_heading]
    section_lower = section.lower()
    assert (
        "config.ini" in section_lower
    ), f"Production cutover section should mention config.ini; got:\n{section}"
    # It must mention the lemonade.repo.path key, since that is the
    # only thing an operator needs to change to point at a new fork.
    assert (
        "lemonade.repo.path" in section_lower or "repo.path" in section_lower
    ), f"Production cutover section should mention lemonade.repo.path; got:\n{section}"


def test_production_cutover_explains_dry_run_before_cron() -> None:
    """The section explains doing a dry-run before enabling cron."""
    text = _read()
    start = text.find("## Production cutover")
    rest = text[start:]
    next_heading = rest.find("\n## ", len("## Production cutover"))
    section = rest if next_heading < 0 else rest[:next_heading]
    section_lower = section.lower()
    assert (
        "dry-run" in section_lower or "dry run" in section_lower
    ), f"Production cutover section should mention dry-run; got:\n{section}"
    assert (
        "cron" in section_lower
    ), f"Production cutover section should mention cron; got:\n{section}"
