"""
Tests for the behavior of the viewer
"""

import os
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from shared import write


class Output:
    """Collects a process's output in memory."""

    def __init__(self) -> None:
        self._chunks: list[str] = []
        self._lock = threading.Lock()

    def append(self, data: bytes) -> None:
        with self._lock:
            self._chunks.append(data.decode("utf-8", errors="replace"))

    def text(self) -> str:
        with self._lock:
            return "".join(self._chunks)


@dataclass
class ViewerProcess:
    """A running viewer process and its captured output."""

    proc: subprocess.Popen[bytes]
    output: Output


@dataclass
class Viewers:
    """Two viewers sharing one server, plus the server's process id."""

    work: Path
    port: int
    port_file: Path
    first: ViewerProcess
    second: ViewerProcess
    server_pid: int


def _prepare_work(work: Path) -> None:
    """Create the debug-build default config the viewer expects in its CWD."""
    css = work / "test" / "css"
    css.mkdir(parents=True, exist_ok=True)
    _ = (css / "a.css").write_text("body{color:#123456}")


def _start_viewer(
    viewer: str,
    work: Path,
    port_file: Path,
    *,
    doc: str = "doc.md",
    extra_args: tuple[str, ...] = (),
    extra_env: dict[str, str] | None = None,
) -> ViewerProcess:
    """Start a viewer in `work`, capturing its output (and the spawned server's)."""
    proc = subprocess.Popen(
        [viewer, doc, *extra_args],
        cwd=work,
        env={
            **os.environ,
            "IGNEOUS_PORT_FILE": str(port_file),
            "IGNEOUS_HEADLESS": "true",
            # Disable GTK's D-Bus single-instance behavior so both viewers run.
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
            **(extra_env or {}),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert proc.stdout is not None
    output = Output()

    def drain() -> None:
        # read1 returns available bytes; read(n) would block until n or EOF.
        while chunk := proc.stdout.read1(4096):
            output.append(chunk)

    threading.Thread(target=drain, daemon=True).start()
    return ViewerProcess(proc=proc, output=output)


def _wait_for(
    predicate: Callable[[], bool], message: Callable[[], str], timeout: float = 10
) -> None:
    """Poll until `predicate` is true, or fail with `message`."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(message())


def _wait_port(port_file: Path, proc: subprocess.Popen[bytes], output: Output) -> int:
    """Wait for the spawned server to write its port, failing if the viewer exits."""
    port: int | None = None

    def port_written() -> bool:
        nonlocal port
        if proc.poll() is not None:
            raise AssertionError(f"viewer exited during startup:\n{_tail(output)}")
        try:
            text = port_file.read_text().strip()
        except FileNotFoundError:
            return False
        if text.isdigit():
            port = int(text)
            return True
        return False

    _wait_for(
        port_written, lambda: f"viewer did not write a port file:\n{_tail(output)}"
    )
    assert port is not None
    return port


def _html_updates(output: Output) -> int:
    """Count the HTML updates the server has sent to its clients."""
    # Relies on the server's INFO logs, which debug builds emit by default.
    return output.text().count("Sending ws message: HtmlUpdate")


def _tail(output: Output, lines: int = 20) -> str:
    """Return the last lines of captured output, for failure messages."""
    return "\n".join(output.text().splitlines()[-lines:])


def _server_pid(viewer_pid: int) -> int | None:
    """Find the `igneous-md serve` child of a viewer, if it has one."""
    # Linux-only, like the application itself.
    try:
        children = (
            Path(f"/proc/{viewer_pid}/task/{viewer_pid}/children").read_text().split()
        )
    except (FileNotFoundError, ProcessLookupError):
        return None

    for child in children:
        try:
            cmdline = Path(f"/proc/{child}/cmdline").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if b"igneous-md" in cmdline and b"serve" in cmdline:
            return int(child)
    return None


def _pid_alive(pid: int) -> bool:
    """Return whether a process still exists."""
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    """Stop a process, escalating to SIGKILL if it ignores SIGTERM."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        _ = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        _ = proc.wait()


@pytest.fixture
def viewers(viewer_binary: str, tmp_path: Path) -> Iterator[Viewers]:
    """Start two viewers on the same document and wait until both are connected."""
    css = tmp_path / "test" / "css"
    css.mkdir(parents=True)
    _ = (css / "a.css").write_text("body{color:#123456}")
    write(tmp_path / "doc.md", "# Hello\n")

    port_file = tmp_path / "port"
    first = _start_viewer(viewer_binary, tmp_path, port_file)
    second: ViewerProcess | None = None
    server_pid: int | None = None

    try:
        port = _wait_port(port_file, first.proc, first.output)
        server_pid = _server_pid(first.proc.pid)
        assert (
            server_pid is not None
        ), f"first viewer did not spawn a server:\n{_tail(first.output)}"

        second = _start_viewer(viewer_binary, tmp_path, port_file)
        _wait_for(
            lambda: _html_updates(first.output) >= 2,
            lambda: (
                "both viewers did not connect to the same server:\n"
                f"--- first viewer ---\n{_tail(first.output)}\n"
                f"--- second viewer ---\n{_tail(second.output)}"
            ),
        )

        yield Viewers(
            work=tmp_path,
            port=port,
            port_file=port_file,
            first=first,
            second=second,
            server_pid=server_pid,
        )
    finally:
        _terminate(first.proc)
        if second is not None:
            _terminate(second.proc)

        if server_pid is not None:
            deadline = time.monotonic() + 5
            while _pid_alive(server_pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            if _pid_alive(server_pid):
                os.kill(server_pid, signal.SIGTERM)


def test_two_viewers_share_one_server(viewers: Viewers) -> None:
    """Two viewers both run and reuse the first viewer's server."""
    assert viewers.first.proc.poll() is None
    assert viewers.second.proc.poll() is None
    assert viewers.port_file.read_text().strip() == str(viewers.port)

    assert _server_pid(viewers.first.proc.pid) == viewers.server_pid
    assert _server_pid(viewers.second.proc.pid) is None
    assert "Started igneous-md server" not in viewers.second.output.text()

    # One HTML update per connected viewer.
    assert _html_updates(viewers.first.output) >= 2


def test_second_viewer_survives_first_exit(viewers: Viewers) -> None:
    """The second viewer keeps working when the viewer that started the server exits."""
    before = _html_updates(viewers.first.output)

    _terminate(viewers.first.proc)

    # check that the server is still running
    assert viewers.second.proc.poll() is None
    with socket.create_connection(("127.0.0.1", viewers.port), timeout=2):
        pass
    write(viewers.work / "doc.md", "# After the first viewer exited\n")

    _wait_for(
        lambda: _html_updates(viewers.first.output) > before,
        lambda: (
            "the second viewer did not receive an update after the first exited:\n"
            f"{_tail(viewers.first.output)}"
        ),
    )

    assert viewers.second.proc.poll() is None


def _cleanup_viewer(viewer: ViewerProcess, server_pid: int | None = None) -> None:
    _terminate(viewer.proc)
    if server_pid is not None and _pid_alive(server_pid):
        try:
            os.kill(server_pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def test_single_viewer_stops_server_and_removes_port_file(
    viewer_binary: str, tmp_path: Path
) -> None:
    """The spawned server exits and removes the port file with its last viewer."""
    _prepare_work(tmp_path)
    write(tmp_path / "doc.md", "# Hello\n")
    port_file = tmp_path / "port"
    viewer = _start_viewer(viewer_binary, tmp_path, port_file)
    server_pid: int | None = None
    try:
        port = _wait_port(port_file, viewer.proc, viewer.output)
        server_pid = _server_pid(viewer.proc.pid)
        assert server_pid is not None
        _wait_for(
            lambda: _html_updates(viewer.output) >= 1,
            lambda: f"viewer did not connect:\n{_tail(viewer.output)}",
        )

        _terminate(viewer.proc)
        _wait_for(
            lambda: not port_file.exists(),
            lambda: f"port file {port_file} was not removed \n{_tail(viewer.output)}",
            timeout=2,
        )
        with pytest.raises(ConnectionRefusedError):
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                pass
    finally:
        _cleanup_viewer(viewer, server_pid)


def test_explicit_port_attaches_without_spawning_server(
    viewer_binary: str, server, tmp_path: Path
) -> None:
    """A viewer with `-p` connects to the existing server and spawns nothing."""
    port_file = tmp_path / "viewer-port"
    viewer = _start_viewer(
        viewer_binary,
        tmp_path,
        port_file,
        doc=str(server.doc),
        extra_args=("-p", str(server.port)),
    )
    try:
        time.sleep(0.4)
        assert viewer.proc.poll() is None
        assert _server_pid(viewer.proc.pid) is None
        assert not port_file.exists()
    finally:
        _cleanup_viewer(viewer)


@pytest.mark.parametrize("stale", ["1", "garbage"])
def test_stale_port_file_spawns_new_server(
    viewer_binary: str, tmp_path: Path, stale: str
) -> None:
    """A stale or invalid port file is discarded and a fresh server is started."""
    _prepare_work(tmp_path)
    write(tmp_path / "doc.md", "# Hello\n")
    port_file = tmp_path / "port"
    _ = port_file.write_text(stale)
    viewer = _start_viewer(viewer_binary, tmp_path, port_file)
    server_pid: int | None = None
    try:

        def new_port_written() -> bool:
            nonlocal server_pid
            if viewer.proc.poll() is not None:
                raise AssertionError(
                    f"viewer exited during startup:\n{_tail(viewer.output)}"
                )
            try:
                text = port_file.read_text().strip()
            except FileNotFoundError:
                return False
            if text.isdigit() and text != stale:
                server_pid = _server_pid(viewer.proc.pid)
                return server_pid is not None
            return False

        _wait_for(
            new_port_written,
            lambda: f"viewer did not write a new port file:\n{_tail(viewer.output)}",
        )
        assert port_file.read_text().strip().isdigit()
    finally:
        _cleanup_viewer(viewer, server_pid)


def test_viewer_update_rate_reaches_server(viewer_binary: str, tmp_path: Path) -> None:
    """`-u/--update-rate` is passed to the server WebSocket query."""
    _prepare_work(tmp_path)
    write(tmp_path / "doc.md", "# Hello\n")
    port_file = tmp_path / "port"
    viewer = _start_viewer(
        viewer_binary, tmp_path, port_file, extra_args=("-u", "60000")
    )
    server_pid: int | None = None
    try:
        _ = _wait_port(port_file, viewer.proc, viewer.output)
        server_pid = _server_pid(viewer.proc.pid)
        _wait_for(
            lambda: _html_updates(viewer.output) >= 1,
            lambda: f"initial HTML update not received:\n{_tail(viewer.output)}",
        )
        before = _html_updates(viewer.output)
        write(tmp_path / "doc.md", "# Changed\n")
        time.sleep(1.5)
        assert _html_updates(viewer.output) == before
    finally:
        _cleanup_viewer(viewer, server_pid)


def test_two_viewers_with_different_documents(
    viewer_binary: str, tmp_path: Path
) -> None:
    """Two viewers share a server while viewing different documents."""
    _prepare_work(tmp_path)
    write(tmp_path / "doc.md", "# First\n")
    write(tmp_path / "other.md", "# Second\n")
    port_file = tmp_path / "port"
    first = _start_viewer(viewer_binary, tmp_path, port_file)
    second: ViewerProcess | None = None
    server_pid: int | None = None
    try:
        _ = _wait_port(port_file, first.proc, first.output)
        server_pid = _server_pid(first.proc.pid)
        assert server_pid is not None

        second = _start_viewer(viewer_binary, tmp_path, port_file, doc="other.md")
        _wait_for(
            lambda: _html_updates(first.output) >= 2,
            lambda: f"second viewer did not connect:\n{_tail(second.output)}",
        )
        assert _server_pid(second.proc.pid) is None

        before = _html_updates(first.output)
        write(tmp_path / "other.md", "# Second changed\n")
        _wait_for(
            lambda: _html_updates(first.output) > before,
            lambda: f"second document update not delivered:\n{_tail(first.output)}",
        )
    finally:
        if second is not None:
            _cleanup_viewer(second)
        _cleanup_viewer(first, server_pid)


def test_viewer_accepts_css_flag(viewer_binary: str, tmp_path: Path) -> None:
    """The `-c/--css` flag is accepted and the viewer starts normally."""
    _prepare_work(tmp_path)
    write(tmp_path / "doc.md", "# Hello\n")
    port_file = tmp_path / "port"
    viewer = _start_viewer(
        viewer_binary, tmp_path, port_file, extra_args=("-c", "dark")
    )
    server_pid: int | None = None
    try:
        _ = _wait_port(port_file, viewer.proc, viewer.output)
        server_pid = _server_pid(viewer.proc.pid)
        assert server_pid is not None
        assert viewer.proc.poll() is None
    finally:
        _cleanup_viewer(viewer, server_pid)
