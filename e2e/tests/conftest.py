"""Pytest fixtures for the igneous-md end-to-end tests."""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from shared import BIN, Server, wait_port, write


@pytest.fixture(scope="session")
def server_binary() -> str:
    """Return the path to the `igneous-md` binary."""
    path = BIN / "igneous-md"
    if not path.is_file():
        pytest.fail(f"{path} not found. Run `cargo build` first.", pytrace=False)
    return str(path)


@pytest.fixture(scope="session")
def viewer_binary() -> str:
    """Return the path to the `igneous-md-viewer` binary."""
    path = BIN / "igneous-md-viewer"
    if not path.is_file():
        pytest.fail(f"{path} not found. Run `cargo build` first.", pytrace=False)
    return str(path)


@pytest.fixture
#  pylint: disable-next=redefined-outer-name
def server(server_binary: str, tmp_path: Path) -> Iterator[Server]:
    """Start a server on a free port with an isolated config and document."""
    config = tmp_path / "config"
    css = config / "css"
    css.mkdir(parents=True)
    _ = (css / "a.css").write_text("body{color:#123456}")
    _ = (css / "b.css").write_text("body{color:#abcdef}")

    doc = tmp_path / "doc.md"
    write(doc, "# Hello\n\nWorld\n")

    port_file = tmp_path / "port"
    proc = subprocess.Popen(
        [server_binary, "--config", str(config), "serve", "--port", "0"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "IGNEOUS_PORT_FILE": str(port_file)},
    )

    try:
        port = wait_port(port_file, proc)
        yield Server(port=port, port_file=port_file, doc=doc, config=config, proc=proc)
    finally:
        proc.terminate()
        try:
            _ = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            _ = proc.wait()
