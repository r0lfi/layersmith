"""Shared test setup."""

import pytest

from layersmith import scanners


@pytest.fixture(autouse=True)
def _fresh_scanner_status():
    """The scanner status snapshot is process-wide; no test may see another's."""
    scanners.forget_status()
    yield
    scanners.forget_status()
