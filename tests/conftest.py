"""Shared pytest fixtures. Tests never touch the real user cache directory."""

from __future__ import annotations

from pathlib import Path

import pytest

from email_cleanup_tool.controller import SpamCleanerController


@pytest.fixture
def cache_path(tmp_path: Path) -> Path:
    return tmp_path / "headers.sqlite"


@pytest.fixture
def controller(cache_path: Path) -> SpamCleanerController:
    ctl = SpamCleanerController(cache_path=cache_path)
    yield ctl
    ctl.close()
