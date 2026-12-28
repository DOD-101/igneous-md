"""Tests for markdown rendering over the WebSocket protocol."""

import json
import re
from urllib.parse import quote

from shared import Server, write
from websockets.sync.client import connect as ws_connect


def render(server: Server, markdown: str) -> str:
    """Write `markdown` to the server's document and return the rendered HTML."""
    write(server.doc, markdown)
    url = (
        f"ws://127.0.0.1:{server.port}/"
        f"?md_path={quote(str(server.doc))}&update_rate=50"
    )
    with ws_connect(url, open_timeout=5) as ws:
        message = json.loads(ws.recv(timeout=5))
    assert message["t"] == "HtmlUpdate"
    return message["c"]["html"]


def test_gfm_elements_rendered(server: Server) -> None:
    """Tables, task lists, strikethrough and code fences render as expected."""
    html = render(
        server,
        "# Heading\n\n"
        "| A | B |\n|---|---|\n| 1 | 2 |\n\n"
        "- [x] done\n- [ ] todo\n\n"
        "~~gone~~\n\n"
        "```rust\nfn main() {}\n```\n",
    )

    assert "<h1" in html and "Heading" in html
    assert "<table>" in html
    assert re.search(r"<th[^>]*>A</th>", html)
    assert "<td" in html and ">1<" in html
    assert "task-list-item" in html
    assert "task-list-item-checkbox" in html
    assert "contains-task-list" in html
    assert "<del>gone</del>" in html
    assert "language-rust" in html


def test_alerts_links_and_images_rendered(server: Server) -> None:
    """Alerts, internal markdown links and local images are post-processed."""
    html = render(
        server,
        "> [!NOTE]\n> This is a note\n\n"
        "[local](./other.md)\n\n"
        "[external](https://example.com)\n\n"
        "![pic](./img.png)\n",
    )

    assert "markdown-alert markdown-alert-note" in html
    assert "markdown-alert-title" in html
    assert "This is a note" in html
    assert re.search(
        r'<a[^>]*onclick="return window.handle_redirect\(&quot;\./other\.md&quot;\)"',
        html,
    )
    assert not re.search(
        r'<a[^>]*onclick="[^"]*"[^>]*href="https://example\.com"', html
    )
    assert 'src="asset://./img.png"' in html


def test_math_rendered(server: Server) -> None:
    """Inline and display math are emitted with the expected Markdown classes."""
    html = render(
        server,
        "Inline $x^2$ math.\n\n$$\ny = x + 1\n$$\n",
    )

    assert 'class="language-math math-inline"' in html
    assert 'class="language-math math-display"' in html
    assert "x^2" in html
    assert "y = x + 1" in html
