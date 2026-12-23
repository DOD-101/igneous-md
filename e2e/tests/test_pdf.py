"""Test for the viewer's PDF export."""

import re
import struct
import zlib
from pathlib import Path

import pytest

from shared import Result, Server, run, start_server, stop_process, write


def test_convert_to_pdf(server: Server, viewer_binary: str, tmp_path: Path) -> None:
    """The viewer exports a valid, non-empty PDF for a served document."""
    out = tmp_path / "out.pdf"

    result: Result = run(
        viewer_binary, server.doc, "-p", str(server.port), "-o", out, timeout=60
    )

    assert result.returncode == 0, result.stderr
    assert "PDF exported successfully" in result.stdout
    data = out.read_bytes()
    assert data.startswith(b"%PDF-")
    assert len(data) > 10_000
    assert pdf_pages(out) >= 1
    text = pdf_text(out)
    assert "Hello" in text
    assert "World" in text


def pdf_text(path: Path) -> str:
    """Extract text from a PDF using poppler's pdftotext."""
    result = run("pdftotext", path, "-")
    assert result.returncode == 0, result.stderr
    return result.stdout


def pdf_pages(path: Path) -> int:
    """Return the number of pages reported by pdfinfo."""
    result = run("pdfinfo", path)
    assert result.returncode == 0, result.stderr
    match = re.search(r"^Pages:\s+(\d+)$", result.stdout, re.MULTILINE)
    assert match is not None, result.stdout
    return int(match.group(1))


def write_png(path: Path, width: int = 64, height: int = 64) -> None:
    """Write a small solid-color PNG to `path`."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        payload = kind + data
        return (
            len(data).to_bytes(4, "big")
            + payload
            + zlib.crc32(payload).to_bytes(4, "big")
        )

    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    _ = path.write_bytes(png)


def test_convert_empty_markdown(server: Server, viewer_binary: str, tmp_path: Path) -> None:
    """An empty document still exports a valid PDF."""
    write(server.doc, "")
    out = tmp_path / "empty.pdf"

    result = run(
        viewer_binary, server.doc, "-p", str(server.port), "-o", out, timeout=60
    )

    assert result.returncode == 0, result.stderr
    assert out.read_bytes().startswith(b"%PDF-")
    assert pdf_pages(out) >= 1
    assert pdf_text(out).strip() == ""


def test_convert_multipage_and_rich_content(
    server: Server, viewer_binary: str, tmp_path: Path
) -> None:
    """Multi-page documents and GFM/math features render into the PDF."""
    paragraphs = "\n\n".join(f"Paragraph {i}" for i in range(80))
    write(
        server.doc,
        "# Multi page\n\n"
        "| COL1 | COL2 |\n|---|---|\n| CELLONE | CELLTWO |\n\n"
        "> [!NOTE]\n> ALERTTEXT\n\n"
        "```rust\nfn main() { CODEWORD }\n```\n\n"
        "Inline $x^2$ math.\n\n"
        + paragraphs
        + "\n",
    )
    out = tmp_path / "rich.pdf"

    result = run(
        viewer_binary, server.doc, "-p", str(server.port), "-o", out, timeout=60
    )

    assert result.returncode == 0, result.stderr
    assert pdf_pages(out) >= 2
    text = pdf_text(out)
    for expected in ("COL1", "COL2", "CELLONE", "CELLTWO", "ALERTTEXT", "CODEWORD"):
        assert expected in text
    assert "Paragraph 79" in text
    assert "[!NOTE]" not in text
    assert "$x^2$" not in text


def test_convert_embeds_relative_image(
    server: Server, viewer_binary: str, tmp_path: Path
) -> None:
    """A relative image is loaded through `asset://` and embedded in the PDF."""
    write_png(tmp_path / "pixel.png")
    write(server.doc, "# Image\n\n![pixel](./pixel.png)\n")
    out = tmp_path / "image.pdf"

    result = run(
        viewer_binary,
        server.doc,
        "-p",
        str(server.port),
        "-o",
        out,
        cwd=tmp_path,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    images = run("pdfimages", "-list", out)
    assert images.returncode == 0, images.stderr
    lines = [line for line in images.stdout.splitlines() if line.strip()]
    assert len(lines) >= 3, images.stdout


def test_convert_special_character_path(
    server: Server, viewer_binary: str, tmp_path: Path
) -> None:
    """Paths with spaces, unicode, `#` and `&` are passed through the viewer URL."""
    doc = server.doc.parent / "doc #1 & ü.md"
    write(doc, "# Special path\n")
    out = tmp_path / "special.pdf"

    result = run(
        viewer_binary, doc, "-p", str(server.port), "-o", out, timeout=60
    )

    assert result.returncode == 0, result.stderr
    assert "Special path" in pdf_text(out)


def test_convert_relative_output_with_spaces(
    server: Server, viewer_binary: str, tmp_path: Path
) -> None:
    """A relative `-o` path is resolved against the viewer's CWD."""
    out = tmp_path / "out file ü.pdf"

    result = run(
        viewer_binary,
        server.doc,
        "-p",
        str(server.port),
        "-o",
        "out file ü.pdf",
        cwd=tmp_path,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert out.is_file()
    assert "Hello" in pdf_text(out)


def test_convert_with_zero_css(
    server_binary: str, viewer_binary: str, tmp_path: Path
) -> None:
    """A config with no stylesheets still exports a valid PDF."""
    config = tmp_path / "config"
    (config / "css").mkdir(parents=True)
    doc = tmp_path / "doc.md"
    write(doc, "# No CSS\n")
    server = start_server(server_binary, config, doc, tmp_path / "port")
    out = tmp_path / "nocss.pdf"
    try:
        result = run(
            viewer_binary, doc, "-p", str(server.port), "-o", out, timeout=60
        )
    finally:
        stop_process(server.proc)

    assert result.returncode == 0, result.stderr
    assert out.read_bytes().startswith(b"%PDF-")
    assert "No CSS" in pdf_text(out)


@pytest.mark.xfail(strict=True, reason="export failure currently exits 0")
def test_convert_invalid_output_path_fails(
    server: Server, viewer_binary: str, tmp_path: Path
) -> None:
    """An unwritable output path fails with a nonzero exit code."""
    out = tmp_path / "missing" / "out.pdf"

    result = run(
        viewer_binary, server.doc, "-p", str(server.port), "-o", out, timeout=60
    )

    assert result.returncode != 0
    assert "PDF export failed" in result.stderr
    assert not out.exists()
