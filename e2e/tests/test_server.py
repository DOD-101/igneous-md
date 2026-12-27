"""Tests for the server lifecycle and WebSocket protocol."""

import json
from pathlib import Path
import socket
import time
from typing import Any
from urllib.parse import quote

import pytest
import websockets.exceptions
from websockets.sync.client import ClientConnection, connect as ws_connect

from shared import Server, run, start_server, stop_process, write


def connect(
    server: Server, path: Path | None = None, update_rate: int = 50
) -> ClientConnection:
    """Open a WebSocket connection to the test server."""
    url = (
        f"ws://127.0.0.1:{server.port}/"
        f"?md_path={quote(str(path or server.doc))}&update_rate={update_rate}"
    )
    return ws_connect(url, open_timeout=5)


def recv(ws: ClientConnection, timeout: float = 5) -> dict[str, Any]:
    """Receive and decode one JSON message."""
    return json.loads(ws.recv(timeout=timeout))


def test_port_file_written(server: Server) -> None:
    """The server writes the right port to the port file."""
    assert server.port_file.read_text().strip() == str(server.port)


def test_serves_markdown(server: Server) -> None:
    """A client receives the rendered markdown as HTML."""
    with connect(server) as ws:
        message = recv(ws)

    assert message["t"] == "HtmlUpdate"
    assert "<h1>Hello</h1>" in message["c"]["html"]


def test_change_css(server: Server) -> None:
    """`ChangeCss` returns the requested stylesheet, minified."""
    with connect(server) as ws:
        _ = recv(ws)
        ws.send(json.dumps({"t": "ChangeCss", "c": {"index": 1, "relative": False}}))
        msg = recv(ws)

    assert msg["t"] == "CssUpdate"
    assert "#abcdef" in msg["c"]["css"]


def test_md_live_reload(server: Server) -> None:
    """Editing the markdown file pushes an updated `HtmlUpdate`."""
    with connect(server) as ws:
        _ = recv(ws)
        write(server.doc, "# Changed\n")
        msg = recv(ws)

    assert msg["t"] == "HtmlUpdate"
    assert "<h1>Changed</h1>" in msg["c"]["html"]


def test_css_live_reload(server: Server) -> None:
    """Editing the css files pushes an updated `HtmlUpdate`."""
    css = "body{color:red}"
    css_changed = "body{background-color:red}"
    with connect(server) as ws:
        _ = recv(ws)
        _ = (server.config / "css" / "_a.css").write_text(css)
        # change detected, but we haven't switched css files
        msg = recv(ws)
        assert msg["t"] == "CssUpdate"
        assert msg["c"] != css

        ws.send(json.dumps({"t": "ChangeCss", "c": {"index": 3, "relative": False}}))
        msg = recv(ws)

        assert msg["t"] == "CssUpdate"
        assert msg["c"]["css"] == css

        _ = (server.config / "css" / "_a.css").write_text(css_changed)
        # update causes two updates
        # TODO: should debounce this in the future
        msg = recv(ws)
        msg = recv(ws)

        assert msg["t"] == "CssUpdate"
        assert msg["c"]["css"] == css_changed


def test_redirect_and_back(server: Server) -> None:
    """`Redirect` serves another file and `RedirectDefault` restores the first."""
    other = server.doc.parent / "other.md"
    write(other, "# Other\n")

    with connect(server) as ws:
        _ = recv(ws)

        ws.send(json.dumps({"t": "Redirect", "c": {"path": str(other)}}))
        msg = recv(ws)
        assert msg["t"] == "HtmlUpdate"
        assert "Other" in msg["c"]["html"]

        ws.send(json.dumps({"t": "RedirectDefault"}))
        msg = recv(ws)
        assert msg["t"] == "HtmlUpdate"
        assert "Hello" in msg["c"]["html"]

        # calling redirect default twice should produce the same output
        ws.send(json.dumps({"t": "RedirectDefault"}))
        msg = recv(ws)
        assert msg["t"] == "HtmlUpdate"
        assert "Hello" in msg["c"]["html"]


def test_missing_md_path_rejected(server: Server) -> None:
    """A handshake without `md_path` is rejected with HTTP 400."""
    url = f"ws://127.0.0.1:{server.port}/?update_rate=50"

    with pytest.raises(websockets.exceptions.InvalidStatus) as error:
        _ = ws_connect(url, open_timeout=5)

    assert error.value.response.status_code == 400


@pytest.mark.parametrize("exit_after_last_client", [True, False])
def test_server_exit_after_last_client(
    server_binary: str, tmp_path: Path, exit_after_last_client: bool
) -> None:
    """The server exits after the last client only when the flag is set."""
    serve_args = ["--port", "0"]
    if exit_after_last_client:
        serve_args.append("--exit-after-last-client")
    server, _ = _custom_server(
        server_binary, tmp_path, {"a.css": "body{color:#123456}"}, serve_args=serve_args
    )
    try:
        # A non-WebSocket connection does not count as a client.
        with socket.create_connection(("127.0.0.1", server.port), timeout=2):
            pass

        with connect(server) as ws:
            msg = recv(ws)
            assert msg["t"] == "HtmlUpdate"

        if exit_after_last_client:
            _ = server.proc.wait(timeout=5)
            assert server.proc.returncode == 0
            with pytest.raises(ConnectionRefusedError):
                with socket.create_connection(("127.0.0.1", server.port), timeout=2):
                    pass
        else:
            time.sleep(0.2)
            assert server.proc.poll() is None
            with socket.create_connection(("127.0.0.1", server.port), timeout=2):
                pass
    finally:
        stop_process(server.proc)


def test_missing_query_rejected(server: Server) -> None:
    """A handshake without a query string is rejected with HTTP 400."""
    with pytest.raises(websockets.exceptions.InvalidStatus) as error:
        _ = ws_connect(f"ws://127.0.0.1:{server.port}/", open_timeout=5)

    assert error.value.response.status_code == 400


@pytest.mark.parametrize("value", ["abc", "-1", "1.5", ""])
def test_invalid_update_rate_rejected(server: Server, value: str) -> None:
    """A non-integer or negative `update_rate` is rejected with HTTP 400."""
    url = (
        f"ws://127.0.0.1:{server.port}/"
        f"?md_path={quote(str(server.doc))}&update_rate={value}"
    )

    with pytest.raises(websockets.exceptions.InvalidStatus) as error:
        _ = ws_connect(url, open_timeout=5)

    assert error.value.response.status_code == 400


def test_malformed_http_does_not_kill_server(server: Server) -> None:
    """Garbage on a TCP connection is ignored and the server keeps serving."""
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
        sock.sendall(b"this is not http\r\n\r\n")

    with connect(server) as ws:
        msg = recv(ws)

    assert msg["t"] == "HtmlUpdate"
    assert "Hello" in msg["c"]["html"]


def _write_css(config: Path, files: dict[str, str]) -> None:
    css = config / "css"
    css.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = css / name
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(content)


def _custom_server(
    server_binary: str,
    tmp_path: Path,
    css: dict[str, str],
    doc_text: str = "# Hello\n",
    serve_args: list[str] | None = None,
) -> tuple[Server, str]:
    config = tmp_path / "config"
    _write_css(config, css)
    doc = tmp_path / "doc.md"
    write(doc, doc_text)
    server = start_server(
        server_binary, config, doc, tmp_path / "port", serve_args=serve_args
    )
    return server, str(doc)


def test_change_css_wraps_and_handles_relative(
    server_binary: str, tmp_path: Path
) -> None:
    """`ChangeCss` supports relative navigation and wraps around both ends."""
    server, _ = _custom_server(
        server_binary,
        tmp_path,
        {
            "a.css": "body{color:#123456}",
            "b.css": "body{color:#654321}",
            "c.css": "body{color:#abcdef}",
        },
    )
    try:
        with connect(server) as ws:
            _ = recv(ws)  # initial HtmlUpdate

            ws.send(
                json.dumps({"t": "ChangeCss", "c": {"index": -1, "relative": True}})
            )
            assert "#abcdef" in recv(ws)["c"]["css"]

            ws.send(json.dumps({"t": "ChangeCss", "c": {"index": 1, "relative": True}}))
            assert "#123456" in recv(ws)["c"]["css"]

            ws.send(
                json.dumps({"t": "ChangeCss", "c": {"index": -1, "relative": True}})
            )
            assert "#abcdef" in recv(ws)["c"]["css"]

            ws.send(
                json.dumps({"t": "ChangeCss", "c": {"index": 3, "relative": False}})
            )
            assert "#123456" in recv(ws)["c"]["css"]
    finally:
        stop_process(server.proc)


def test_empty_css_dir_returns_empty_css(server_binary: str, tmp_path: Path) -> None:
    """A config with no CSS still answers `ChangeCss` with an empty stylesheet."""
    server, _ = _custom_server(server_binary, tmp_path, {})
    try:
        with connect(server) as ws:
            _ = recv(ws)  # initial HtmlUpdate
            ws.send(json.dumps({"t": "ChangeCss", "c": {"index": 1, "relative": True}}))
            msg = recv(ws)

        assert msg["t"] == "CssUpdate"
        assert msg["c"]["css"] == ""
    finally:
        stop_process(server.proc)


def test_css_ordering_bundling_and_filtering(
    server_binary: str, tmp_path: Path
) -> None:
    """Only top-level `.css` files are exposed, sorted by name, with imports bundled."""
    server, _ = _custom_server(
        server_binary,
        tmp_path,
        {
            "a.css": "body{color:#123456}",
            "b.css": '@import url("./a.css");\n.x{color:#654321}',
            "z.txt": "not css",
            "sub/c.css": "body{color:#abcdef}",
        },
    )
    try:
        with connect(server) as ws:
            _ = recv(ws)  # initial HtmlUpdate

            ws.send(
                json.dumps({"t": "ChangeCss", "c": {"index": 0, "relative": False}})
            )
            first = recv(ws)["c"]["css"]
            assert "#123456" in first
            assert "#abcdef" not in first

            ws.send(
                json.dumps({"t": "ChangeCss", "c": {"index": 1, "relative": False}})
            )
            second = recv(ws)["c"]["css"]
            assert "#123456" in second
            assert "#654321" in second
            assert "#abcdef" not in second
    finally:
        stop_process(server.proc)


def test_redirect_missing_file_returns_error_and_recovers(server: Server) -> None:
    """Redirecting to a missing file returns an error without killing the connection."""
    missing = server.doc.parent / "missing.md"

    with connect(server) as ws:
        _ = recv(ws)
        ws.send(json.dumps({"t": "Redirect", "c": {"path": str(missing)}}))
        msg = recv(ws)
        assert msg["t"] == "Error"
        assert "No such file" in msg["c"]["msg"]

        ws.send(json.dumps({"t": "RedirectDefault"}))
        msg = recv(ws)
        assert msg["t"] == "HtmlUpdate"
        assert "Hello" in msg["c"]["html"]


def test_invalid_client_messages_are_ignored(server: Server) -> None:
    """Malformed JSON and unknown message types do not break the connection."""
    with connect(server) as ws:
        _ = recv(ws)
        _ = ws.send("not json")
        _ = ws.send(json.dumps({"t": "NoSuchMessage"}))
        ws.send(json.dumps({"t": "ChangeCss", "c": {"index": 1, "relative": False}}))
        msg = recv(ws)

    assert msg["t"] == "CssUpdate"
    assert "#abcdef" in msg["c"]["css"]


def test_clients_have_independent_redirects_and_updates(server: Server) -> None:
    """Redirects are per-connection and file updates only go to affected clients."""
    other = server.doc.parent / "other.md"
    write(other, "# Other\n")

    with connect(server) as first, connect(server) as second:
        _ = recv(first)
        _ = recv(second)

        first.send(json.dumps({"t": "Redirect", "c": {"path": str(other)}}))
        msg = recv(first)
        assert msg["t"] == "HtmlUpdate"
        assert "Other" in msg["c"]["html"]

        with pytest.raises(TimeoutError):
            _ = recv(second, timeout=0.3)

        write(server.doc, "# Changed\n")
        msg = recv(second)
        assert msg["t"] == "HtmlUpdate"
        assert "Changed" in msg["c"]["html"]

        with pytest.raises(TimeoutError):
            _ = recv(first, timeout=0.3)

        write(other, "# Other changed\n")
        msg = recv(first)
        assert msg["t"] == "HtmlUpdate"
        assert "Other changed" in msg["c"]["html"]


def _recv_matching(
    ws: ClientConnection, predicate, timeout: float = 5
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        msg = recv(ws, timeout=max(0.05, deadline - time.monotonic()))
        if predicate(msg):
            return msg
    raise AssertionError("no matching message received")


def test_config_reload_sent_to_all_clients(server: Server) -> None:
    """Adding a stylesheet pushes a `CssUpdate` to every connected client."""
    new_css = "body{color:#13579b}"
    with connect(server) as first, connect(server) as second:
        _ = recv(first)
        _ = recv(second)
        _ = (server.config / "css" / "_a.css").write_text(new_css)

        for ws in (first, second):
            msg = _recv_matching(
                ws,
                lambda m: m["t"] == "CssUpdate" and "#13579b" in m["c"]["css"],
            )
            assert "#13579b" in msg["c"]["css"]


def test_config_reload_visible_to_new_client(server: Server) -> None:
    """A client connecting after a config reload receives the new stylesheet."""
    new_css = "body{color:#13579b}"
    with connect(server) as first:
        _ = recv(first)
        _ = (server.config / "css" / "_a.css").write_text(new_css)
        _ = _recv_matching(
            first,
            lambda m: m["t"] == "CssUpdate" and "#13579b" in m["c"]["css"],
        )

        with connect(server) as second:
            _ = recv(second)
            second.send(
                json.dumps({"t": "ChangeCss", "c": {"index": 0, "relative": False}})
            )
            msg = recv(second)

    assert msg["t"] == "CssUpdate"
    assert "#13579b" in msg["c"]["css"]


@pytest.mark.xfail(strict=True, reason="removing all CSS sends no CssUpdate")
def test_removing_css_file_pushes_empty_update(
    server_binary: str, tmp_path: Path
) -> None:
    """Deleting the only stylesheet pushes an empty `CssUpdate`."""
    server, _ = _custom_server(
        server_binary, tmp_path, {"a.css": "body{color:#123456}"}
    )
    try:
        with connect(server) as ws:
            _ = recv(ws)
            (server.config / "css" / "a.css").unlink()
            msg = _recv_matching(ws, lambda m: m["t"] == "CssUpdate", timeout=1)
            assert msg["c"]["css"] == ""
    finally:
        stop_process(server.proc)


def test_missing_md_created_and_recreated_later(
    server_binary: str, tmp_path: Path
) -> None:
    """A missing document sends no update until it exists, and survives recreation."""
    config = tmp_path / "config"
    _write_css(config, {"a.css": "body{color:#123456}"})
    doc = tmp_path / "later.md"
    server = start_server(server_binary, config, doc, tmp_path / "port")
    try:
        with connect(server) as ws:
            with pytest.raises(TimeoutError):
                _ = recv(ws, timeout=0.3)

            write(doc, "# Appeared\n")
            msg = _recv_matching(
                ws, lambda m: m["t"] == "HtmlUpdate" and "Appeared" in m["c"]["html"]
            )
            assert "Appeared" in msg["c"]["html"]

            doc.unlink()
            time.sleep(0.2)
            write(doc, "# Recreated\n")
            msg = _recv_matching(
                ws, lambda m: m["t"] == "HtmlUpdate" and "Recreated" in m["c"]["html"]
            )
            assert "Recreated" in msg["c"]["html"]
    finally:
        stop_process(server.proc)


def test_port_file_removed_when_last_client_exits(
    server_binary: str, tmp_path: Path
) -> None:
    """The server exits and removes its port file after the last client disconnects."""
    server, _ = _custom_server(
        server_binary,
        tmp_path,
        {"a.css": "body{color:#123456}"},
        serve_args=["--port", "0", "--exit-after-last-client"],
    )
    try:
        with connect(server) as ws:
            _ = recv(ws)

        server.proc.wait(timeout=5)
        assert server.proc.returncode == 0
        deadline = time.monotonic() + 5
        while server.port_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not server.port_file.exists()
    finally:
        stop_process(server.proc)


def test_explicit_port_and_port_file_flags(server_binary: str, tmp_path: Path) -> None:
    """`--port` and `--port-file` are honored."""
    config = tmp_path / "config"
    _write_css(config, {"a.css": "body{color:#123456}"})
    doc = tmp_path / "doc.md"
    write(doc, "# Hello\n")
    port_file = tmp_path / "custom-port"

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    server = start_server(
        server_binary,
        config,
        doc,
        port_file,
        serve_args=["--port", str(port), "--port-file", str(port_file)],
        port_file_env=False,
    )
    try:
        assert server.port == port
        assert port_file.read_text().strip() == str(port)
        with connect(server) as ws:
            assert recv(ws)["t"] == "HtmlUpdate"
    finally:
        stop_process(server.proc)


def test_port_and_port_file_environment_variables(
    server_binary: str, tmp_path: Path
) -> None:
    """`IGNEOUS_PORT` and `IGNEOUS_PORT_FILE` configure the server."""
    config = tmp_path / "config"
    _write_css(config, {"a.css": "body{color:#123456}"})
    doc = tmp_path / "doc.md"
    write(doc, "# Hello\n")
    port_file = tmp_path / "env-port"

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    server = start_server(
        server_binary,
        config,
        doc,
        port_file,
        serve_args=[],
        port_file_env=False,
        env={
            "IGNEOUS_PORT": str(port),
            "IGNEOUS_PORT_FILE": str(port_file),
        },
    )
    try:
        assert server.port == port
        with connect(server) as ws:
            assert recv(ws)["t"] == "HtmlUpdate"
    finally:
        stop_process(server.proc)


def test_server_fails_when_port_in_use(server_binary: str, tmp_path: Path) -> None:
    """Binding an already-used port exits nonzero with a bind error."""
    config = tmp_path / "config"
    _write_css(config, {"a.css": "body{color:#123456}"})
    port_file = tmp_path / "port"

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]

        result = run(
            server_binary,
            "--config",
            config,
            "serve",
            "--port",
            str(port),
            env={"IGNEOUS_PORT_FILE": str(port_file)},
        )

    assert result.returncode != 0
    assert "Failed to bind" in result.stderr
    assert not port_file.exists()


def test_server_overwrites_stale_port_file(server_binary: str, tmp_path: Path) -> None:
    """A pre-existing port file is replaced on startup."""
    config = tmp_path / "config"
    _write_css(config, {"a.css": "body{color:#123456}"})
    doc = tmp_path / "doc.md"
    write(doc, "# Hello\n")
    port_file = tmp_path / "port"
    _ = port_file.write_text("1")

    server = start_server(server_binary, config, doc, port_file, ignore_port_file="1")
    try:
        assert server.port != 1
        assert port_file.read_text().strip() == str(server.port)
    finally:
        stop_process(server.proc)


def test_missing_css_dir_fails_cleanly(server_binary: str, tmp_path: Path) -> None:
    """A config directory without `css/` exits with a clear error."""
    config = tmp_path / "config"
    config.mkdir()
    port_file = tmp_path / "port"

    result = run(
        server_binary,
        "--config",
        config,
        "serve",
        "--port",
        "0",
        env={"IGNEOUS_PORT_FILE": str(port_file)},
    )

    assert result.returncode == 1
    assert "Failed to read the config files" in result.stderr
