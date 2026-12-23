"""Tests for the command-line interface of both binaries."""

import re
from pathlib import Path

from shared import Result, run


def test_version(server_binary: str) -> None:
    """`--version` prints a semantic version."""
    result: Result = run(server_binary, "--version")

    assert result.returncode == 0
    assert re.search(r"\d+\.\d+\.\d+", result.stdout)


def test_missing_config(server_binary: str, tmp_path: Path) -> None:
    """`serve` fails when the config directory does not exist."""
    result: Result = run(server_binary, "--config", tmp_path / "missing", "serve")

    assert result.returncode == 1
    assert "Failed to read the config files" in result.stderr


def test_viewer_requires_path(viewer_binary: str) -> None:
    """The viewer rejects a run without a markdown path."""
    result: Result = run(viewer_binary)

    assert result.returncode == 2
