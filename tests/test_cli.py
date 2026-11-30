"""Tests for CLI module."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from downloads_agent.config import Config


def test_cli_no_command(capsys: pytest.CaptureFixture[str]) -> None:
    """CLI with no command should print help and exit 0."""
    with patch("sys.argv", ["downloads-agent"]), pytest.raises(SystemExit) as exc_info:
        from downloads_agent.cli import main

        main()
    assert exc_info.value.code == 0


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    """CLI --version should print version."""
    with (
        patch("sys.argv", ["downloads-agent", "--version"]),
        pytest.raises(SystemExit) as exc_info,
    ):
        from downloads_agent.cli import main

        main()
    assert exc_info.value.code == 0


def test_cli_scan_missing_dir(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """CLI scan should exit 1 for missing downloads dir."""
    from downloads_agent.cli import main

    config_file = tmp_path / "config.yaml"
    import yaml

    config_file.write_text(
        yaml.dump(
            {
                "downloads_dir": str(tmp_path / "nonexistent"),
                "archive_dir": str(tmp_path / "archive"),
            }
        )
    )

    with (
        patch("sys.argv", ["downloads-agent", "--config", str(config_file), "scan"]),
        pytest.raises(SystemExit) as exc_info,
    ):
        main()
    assert exc_info.value.code == 1


def test_cli_run_exit_code_on_failure(default_config: Config, tmp_path: Path) -> None:
    """CLI run --execute should exit 1 when there are failures."""
    import argparse

    from downloads_agent.cli import _cmd_run

    # Create a file that will fail to move (destination parent is a file, not dir)
    downloads = default_config.downloads_dir
    f = downloads / "doc.pdf"
    f.write_text("test")

    old_ts = (datetime.now(UTC) - timedelta(days=60)).timestamp()
    os.utime(f, (old_ts, old_ts))

    args = argparse.Namespace(
        config=None,
        execute=True,
        quiet=True,
        no_notify=True,
        json=False,
    )

    # Mock scan to return a file, and execute to return a result with failures
    from downloads_agent.executor import ExecutionResult

    mock_result = ExecutionResult(
        moved=0, failed=1, skipped=0, total_size=0, log_path=tmp_path / "log.json"
    )

    with (
        patch("downloads_agent.cli.load_config", return_value=default_config),
        patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None),
        patch("downloads_agent.executor.execute", return_value=mock_result),
        patch("downloads_agent.executor.acquire_lock"),
        patch("downloads_agent.executor.release_lock"),
        pytest.raises(SystemExit) as exc_info,
    ):
        _cmd_run(args)
    assert exc_info.value.code == 1


def test_cli_undo_invalid_run_id() -> None:
    """CLI undo with path traversal should exit 1."""
    from downloads_agent.cli import main

    with (
        patch("sys.argv", ["downloads-agent", "undo", "../../../etc/passwd"]),
        pytest.raises(SystemExit) as exc_info,
    ):
        main()
    assert exc_info.value.code == 1


def test_cli_no_verbose_flag() -> None:
    """CLI should not have --verbose flag (dead flag removed)."""
    from downloads_agent.cli import main

    with (
        patch("sys.argv", ["downloads-agent", "--verbose", "scan"]),
        pytest.raises(SystemExit),
    ):
        # --verbose is no longer recognized
        main()


def test_cli_scan_survives_interrupted_listing(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The manual scan command retries an interrupted listing like the cron path does."""
    from downloads_agent.cli import main

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / "a.txt").write_text("a")
    config_file = tmp_path / "config.yaml"
    import yaml

    config_file.write_text(
        yaml.dump(
            {
                "downloads_dir": str(downloads),
                "archive_dir": str(tmp_path / "archive"),
            }
        )
    )
    real_scandir = os.scandir
    calls = {"n": 0}

    def fake(path: str) -> AbstractContextManager[Iterator[os.DirEntry[str]]]:
        if Path(path) == downloads:
            calls["n"] += 1
            if calls["n"] == 1:
                raise InterruptedError(4, "Interrupted system call", str(path))
        return real_scandir(path)

    # MOCK-JUSTIFY: EINTR from opendir cannot be produced on a real directory.
    with (
        patch(
            "sys.argv",
            ["downloads-agent", "--json", "--config", str(config_file), "scan"],
        ),
        patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None),
        patch("os.scandir", side_effect=fake),
        patch("time.sleep"),
    ):
        main()

    import json

    assert json.loads(capsys.readouterr().out)["total_files"] == 1
    assert calls["n"] == 3  # interrupted, retried, then scan() lists once more
