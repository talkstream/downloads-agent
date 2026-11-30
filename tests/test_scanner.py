"""Tests for scanner module."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from downloads_agent.config import Config
from downloads_agent.scanner import scan


def test_scan_returns_only_inactive(populated_downloads: Config) -> None:
    """Active files should not appear in scan results."""
    with patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None):
        items = scan(populated_downloads)

    names = {item.name for item in items}
    # Old files should be present
    assert "report.pdf" in names
    assert "photo.jpg" in names
    # Active files should NOT be present
    assert "recent.pdf" not in names
    assert "fresh.jpg" not in names


def test_scan_ignores_hidden_files(populated_downloads: Config) -> None:
    """Hidden files (starting with .) should be skipped."""
    with patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None):
        items = scan(populated_downloads)

    names = {item.name for item in items}
    assert ".DS_Store" not in names


def test_scan_ignores_configured_dirs(populated_downloads: Config) -> None:
    """Directories in ignore_dirs should be skipped."""
    with patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None):
        items = scan(populated_downloads)

    names = {item.name for item in items}
    assert "Archive" not in names


def test_scan_includes_old_directories(populated_downloads: Config) -> None:
    """Old directories should be included as items."""
    with patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None):
        items = scan(populated_downloads)

    dirs = [item for item in items if item.is_dir]
    dir_names = {d.name for d in dirs}
    assert "old_project" in dir_names
    assert "active_project" not in dir_names


def test_scan_collects_correct_metadata(populated_downloads: Config) -> None:
    """FileInfo should have correct extension and size."""
    with patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None):
        items = scan(populated_downloads)

    pdf = next(item for item in items if item.name == "report.pdf")
    assert pdf.extension == "pdf"
    assert pdf.size > 0
    assert not pdf.is_dir


def test_scan_empty_directory(default_config: Config) -> None:
    """Scan should return empty list for empty directory."""
    with patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None):
        items = scan(default_config)

    assert items == []


def test_scan_nonexistent_directory(default_config: Config) -> None:
    """Scan should return empty list if directory doesn't exist."""
    import shutil

    shutil.rmtree(default_config.downloads_dir)

    items = scan(default_config)
    assert items == []


def test_scan_respects_spotlight_date(populated_downloads: Config) -> None:
    """If Spotlight returns a recent date, file should be considered active."""
    recent = datetime.now(UTC) - timedelta(days=5)

    def mock_spotlight(path: Path) -> datetime | None:
        if path.name == "report.pdf":
            return recent
        return None

    with patch(
        "downloads_agent.scanner._get_spotlight_last_used", side_effect=mock_spotlight
    ):
        items = scan(populated_downloads)

    names = {item.name for item in items}
    # report.pdf has recent spotlight date → should not be archived
    assert "report.pdf" not in names
    # Others still should be
    assert "photo.jpg" in names


ScandirFn = Callable[[str], AbstractContextManager[Iterator["os.DirEntry[str]"]]]


def _interrupting_scandir(
    root: Path, failures: int, error: type[OSError] = InterruptedError
) -> tuple[ScandirFn, dict[str, int]]:
    """Return an os.scandir stand-in that raises ``error`` on the first ``failures``
    listings of ``root``, then lists for real. Other directories list normally."""
    real_scandir = os.scandir
    calls = {"n": 0}

    def fake(path: str) -> AbstractContextManager[Iterator[os.DirEntry[str]]]:
        if Path(path) != root:
            return real_scandir(path)
        calls["n"] += 1
        if calls["n"] <= failures:
            raise error(4, "Interrupted system call", str(path))
        return real_scandir(path)

    return fake, calls


def test_scan_retries_when_listing_is_interrupted(populated_downloads: Config) -> None:
    """EINTR from opendir (cron run, 29 Nov 2026) is retried instead of aborting the run."""
    with patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None):
        expected = {item.name for item in scan(populated_downloads)}
        fake, calls = _interrupting_scandir(
            populated_downloads.downloads_dir, failures=1
        )
        # MOCK-JUSTIFY: EINTR from opendir needs a signal at an exact moment; the real
        # filesystem cannot be put into that state, so the OS boundary is replaced.
        with patch("os.scandir", side_effect=fake), patch("time.sleep"):
            items = scan(populated_downloads)

    assert {item.name for item in items} == expected
    assert calls["n"] == 2


def test_scan_gives_up_after_repeated_interrupts(populated_downloads: Config) -> None:
    """Persistent EINTR still fails loudly, so cron reports it instead of an empty run."""
    fake, calls = _interrupting_scandir(populated_downloads.downloads_dir, failures=10)
    # MOCK-JUSTIFY: same as above, the interrupted opendir cannot be produced for real.
    with (
        patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None),
        patch("os.scandir", side_effect=fake),
        patch("time.sleep"),
        pytest.raises(InterruptedError),
    ):
        scan(populated_downloads)

    assert calls["n"] == 3


def test_scan_does_not_retry_other_errors(populated_downloads: Config) -> None:
    """Only EINTR is retried: a refusal such as PermissionError surfaces at once."""
    fake, calls = _interrupting_scandir(
        populated_downloads.downloads_dir, failures=10, error=PermissionError
    )
    # MOCK-JUSTIFY: a TCC refusal for ~/Downloads cannot be produced inside tmp_path.
    with (
        patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None),
        patch("os.scandir", side_effect=fake),
        patch("time.sleep"),
        pytest.raises(PermissionError),
    ):
        scan(populated_downloads)

    assert calls["n"] == 1


def test_scan_returns_items_sorted_by_name(populated_downloads: Config) -> None:
    """scan() promises its results sorted by name."""
    with patch("downloads_agent.scanner._get_spotlight_last_used", return_value=None):
        names = [item.name for item in scan(populated_downloads)]

    assert len(names) > 1
    assert names == sorted(names)
