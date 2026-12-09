"""Pytest path setup for the source-tree backend package."""

import os
import sys
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture
def six_pair_archive() -> Path:
    """Replay an explicit benign acceptance project without vendoring its contents."""
    configured = os.environ.get("HELIX_TEST_SIX_PAIR_ARCHIVE")
    if not configured:
        pytest.skip("Set HELIX_TEST_SIX_PAIR_ARCHIVE to a validated six-pair project archive")
    archive = Path(configured)
    assert archive.is_file(), f"Configured acceptance archive is missing: {archive}"
    return archive
