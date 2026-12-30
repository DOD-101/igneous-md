"""Shared types and helpers for the igneous-md end-to-end tests."""

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BIN = Path(os.environ.get("IGNEOUS_BIN_DIR", str(ROOT / "target" / "debug")))
Result = subprocess.CompletedProcess[str]


@dataclass
class Server:
    """A running `igneous-md serve` process and the files it uses."""

    port: int
    port_file: Path
    doc: Path
    config: Path
    proc: subprocess.Popen[str]


def run(
    *args: str | Path,
    env: dict[str, str] | None = None,
    timeout: float = 30,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Runs a command and returns its captured result."""
    return subprocess.run(
        [str(arg) for arg in args],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
        cwd=cwd,
        env={**os.environ, **(env or {})},
    )


def stop_process(proc: subprocess.Popen[str]) -> None:
    """Stop a process, escalating to SIGKILL if it ignores SIGTERM."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        _ = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        _ = proc.wait()


def start_server(
    binary: str,
    config: Path,
    doc: Path,
    port_file: Path,
    *,
    serve_args: list[str] | None = None,
    env: dict[str, str] | None = None,
    port_file_env: bool = True,
    ignore_port_file: str | None = None,
) -> Server:
    """Start a server and wait until it writes its port file."""
    process_env = {**os.environ, **(env or {})}
    if port_file_env:
        process_env["IGNEOUS_PORT_FILE"] = str(port_file)
    args = ["--port", "0"] if serve_args is None else serve_args
    proc = subprocess.Popen(
        [binary, "--config", str(config), "serve", *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=process_env,
    )
    try:
        port = wait_port(port_file, proc, ignore=ignore_port_file)
    except BaseException:
        stop_process(proc)
        raise
    return Server(port=port, port_file=port_file, doc=doc, config=config, proc=proc)


def write(path: Path, text: str) -> None:
    """Write text and bump the mtime so the server always sees the change."""
    _ = path.write_text(text)
    future = time.time() + 2
    os.utime(path, (future, future))


def wait_port(
    port_file: Path,
    proc: subprocess.Popen[str],
    timeout: float = 10,
    ignore: str | None = None,
) -> int:
    """Poll until the server writes its port, failing early if it exits."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            _, stderr = proc.communicate()
            raise AssertionError(f"server exited during startup:\n{stderr}")
        try:
            text = port_file.read_text().strip()
        except FileNotFoundError:
            text = ""
        if text.isdigit() and text != ignore:
            return int(text)
        time.sleep(0.05)
    raise AssertionError("server did not write its port file")
