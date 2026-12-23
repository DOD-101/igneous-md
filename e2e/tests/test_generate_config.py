"""Tests for `igneous-md generate-config`, using a fake curl to stay offline."""

import os
from pathlib import Path

from shared import Result, run


def fake_curl(tmp_path: Path) -> Path:
    """Create a `curl` stub that returns valid CSS, and return its directory."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "curl"
    _ = script.write_text("#!/bin/sh\nprintf '.markdown-body { color: #fff; }\\n'\n")
    script.chmod(0o755)
    return bindir


def test_generate_config(server_binary: str, tmp_path: Path) -> None:
    """Generating writes the expected files with adjusted CSS."""
    config = tmp_path / "config"
    env = {"PATH": f"{fake_curl(tmp_path)}:{os.environ['PATH']}"}

    result: Result = run(server_binary, "--config", config, "generate-config", env=env)

    assert result.returncode == 0, result.stderr
    files = {path.relative_to(config).as_posix() for path in config.rglob("*.css")}
    assert files == {
        "css/github-markdown-dark.css",
        "css/github-markdown-dark-centered.css",
        "css/github-markdown-light.css",
        "css/github-markdown-light-centered.css",
        "css/hljs/github-dark.css",
        "css/hljs/github-light.css",
    }

    dark = (config / "css/github-markdown-dark.css").read_text()
    assert '@import url("./hljs/github-dark.css")' in dark
    assert "--color-0" in dark

    centered = (config / "css/github-markdown-dark-centered.css").read_text()
    assert "max-width: 830px" in centered


def test_existing_config_requires_overwrite(server_binary: str, tmp_path: Path) -> None:
    """A second run fails unless `--overwrite` is given."""
    config = tmp_path / "config"
    env = {"PATH": f"{fake_curl(tmp_path)}:{os.environ['PATH']}"}
    assert (
        run(server_binary, "--config", config, "generate-config", env=env).returncode
        == 0
    )

    result: Result = run(server_binary, "--config", config, "generate-config", env=env)
    assert result.returncode == 1
    assert "config dir already exists" in result.stderr.lower()

    stale = config / "css/github-markdown-dark.css"
    _ = stale.write_text("stale")
    result = run(
        server_binary, "--config", config, "generate-config", "--overwrite", env=env
    )
    assert result.returncode == 0, result.stderr
    assert "stale" not in stale.read_text()
    assert "#fff" in stale.read_text()


def test_missing_curl(server_binary: str, tmp_path: Path) -> None:
    """A missing `curl` produces a clear error."""
    empty = tmp_path / "empty"
    empty.mkdir()

    result: Result = run(
        server_binary,
        "--config",
        tmp_path / "config",
        "generate-config",
        env={"PATH": str(empty)},
    )

    assert result.returncode == 1
    assert "curl" in result.stderr.lower()


def test_generate_config_fetches_expected_urls(
    server_binary: str, tmp_path: Path
) -> None:
    """Each expected stylesheet URL is fetched with curl."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "curl.log"
    script = bindir / "curl"
    script.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" >> {log}\n"
        "printf 'body { color: #fff; }\\n'\n"
    )
    script.chmod(0o755)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}"}

    result = run(
        server_binary,
        "--config",
        tmp_path / "config",
        "generate-config",
        env=env,
    )

    assert result.returncode == 0, result.stderr
    called = log.read_text()
    assert "--fail" in called
    assert "--location" in called
    for url in (
        "github-markdown-css/refs/tags/v5.8.1/github-markdown-dark.css",
        "github-markdown-css/refs/tags/v5.8.1/github-markdown-light.css",
        "highlight.js/refs/tags/11.11.1/src/styles/github-dark.css",
        "highlight.js/refs/tags/11.11.1/src/styles/github.css",
    ):
        assert url in called


def test_generate_config_curl_failure(
    server_binary: str, tmp_path: Path
) -> None:
    """A failing curl reports the URL and curl's stderr."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "curl"
    script.write_text(
        "#!/bin/sh\necho 'curl: (22) The requested URL returned error: 404' >&2\nexit 22\n"
    )
    script.chmod(0o755)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}"}

    result = run(
        server_binary,
        "--config",
        tmp_path / "config",
        "generate-config",
        env=env,
    )

    assert result.returncode == 1
    assert "Curl encountered an error" in result.stderr
    assert "github-markdown-css" in result.stderr or "highlight.js" in result.stderr
    assert "404" in result.stderr


def test_generate_config_invalid_utf8(
    server_binary: str, tmp_path: Path
) -> None:
    """Invalid UTF-8 output from curl is reported."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "curl"
    script.write_text("#!/bin/sh\nprintf '\\377'\n")
    script.chmod(0o755)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}"}

    result = run(
        server_binary,
        "--config",
        tmp_path / "config",
        "generate-config",
        env=env,
    )

    assert result.returncode == 1
    assert "invalid" in result.stderr.lower()


def test_generate_config_config_path_is_file(
    server_binary: str, tmp_path: Path
) -> None:
    """A config path that is a regular file fails cleanly."""
    config = tmp_path / "config"
    _ = config.write_text("not a directory")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "curl"
    script.write_text("#!/bin/sh\nprintf 'body { color: #fff; }\\n'\n")
    script.chmod(0o755)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}"}

    result = run(
        server_binary,
        "--config",
        config,
        "generate-config",
        env=env,
    )

    assert result.returncode == 1
    assert "Failed to generate the config" in result.stderr
