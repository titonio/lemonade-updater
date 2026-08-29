"""Tests for ``_strip_markdown_fences`` (src/lemonade_updater/resolver/run.py).

Regression coverage for two real preamble-leakage bugs that committed
LLM reasoning text as file content (corrupting ``CMakeLists.txt`` and
``docs/guide/configuration/custom-models.md`` on the fork):

1. The LLM emitted ``[entire resolved file]`` as its delimiter instead
   of the instructed ``===FILE_START===``. The old regex only matched
   ``===FILE_START===`` so the bracket placeholder and the reasoning
   after it passed through unstripped and were written to disk.

2. The LLM emitted the delimiter MULTIPLE times (it restarted its
   answer after more reasoning). The old code took content after the
   FIRST delimiter, committing the intermediate prose and the later
   delimiters as literal file content.

The fix recognises bracket-placeholder delimiters and takes content
after the LAST delimiter.
"""

from __future__ import annotations

from lemonade_updater.resolver.run import _strip_markdown_fences


def test_strips_preamble_before_file_start_delimiter() -> None:
    content = (
        "Let me analyze the conflict first.\n\n"
        "The fork adds a KATEX block.\n\n"
        "===FILE_START===\n"
        "cmake_minimum_required(VERSION 3.12...3.28)\n"
        "project(lemon)\n"
    )
    assert _strip_markdown_fences(content) == (
        "cmake_minimum_required(VERSION 3.12...3.28)\nproject(lemon)\n"
    )


def test_recognises_bracket_placeholder_delimiter() -> None:
    """Regression: ``[entire resolved file]`` was not recognised as a delimiter."""
    content = (
        "[entire resolved file]\n\n"
        "I'll write out the full content now.\n\n"
        "===FILE_START===\n"
        "cmake_minimum_required(VERSION 3.12...3.28)\n"
    )
    out = _strip_markdown_fences(content)
    assert out == "cmake_minimum_required(VERSION 3.12...3.28)\n"
    assert "[entire resolved file]" not in out
    assert "I'll write" not in out


def test_takes_content_after_last_delimiter_when_emitted_multiple_times() -> None:
    """Regression: multiple delimiters committed intermediate prose as content."""
    content = (
        "Preamble one.\n\n"
        "===FILE_START===\n"
        "first attempt body\n\n"
        "Let me restart.\n\n"
        "===FILE_START===\n"
        "more reasoning\n\n"
        "===FILE_START===\n"
        "cmake_minimum_required(VERSION 3.12...3.28)\n"
        "project(lemon)\n"
    )
    out = _strip_markdown_fences(content)
    assert out == "cmake_minimum_required(VERSION 3.12...3.28)\nproject(lemon)\n"
    assert "Preamble one" not in out
    assert "first attempt body" not in out
    assert "Let me restart" not in out
    assert "===FILE_START===" not in out


def test_strips_full_markdown_fence() -> None:
    content = "```cmake\ncmake_minimum_required(VERSION 3.12...3.28)\n```\n"
    assert _strip_markdown_fences(content) == "cmake_minimum_required(VERSION 3.12...3.28)\n"


def test_strips_trailing_fence_only() -> None:
    content = "cmake_minimum_required(VERSION 3.12...3.28)\nproject(lemon)\n```\n"
    assert _strip_markdown_fences(content) == (
        "cmake_minimum_required(VERSION 3.12...3.28)\nproject(lemon)\n"
    )


def test_passthrough_when_no_patterns_match() -> None:
    content = "cmake_minimum_required(VERSION 3.12...3.28)\nproject(lemon)\n"
    assert _strip_markdown_fences(content) == content


def test_recognises_decorative_delimiter_variants() -> None:
    for delim in ("<<<FILE_START>>>", "---FILE_START---", "=== FILE_START ==="):
        content = f"reasoning\n\n{delim}\nbody line\n"
        assert _strip_markdown_fences(content) == "body line\n", delim
