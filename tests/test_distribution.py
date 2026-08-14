"""Regression tests for the supported container and scheduled-run contract."""

from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.mark.unit
def test_container_defaults_match_installed_browser():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "ENV PLAYWRIGHT_BROWSER_CHANNEL=chromium" in dockerfile
    assert "ENV HEADLESS=1" in dockerfile


@pytest.mark.unit
def test_documented_container_run_persists_application_data():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert "linkedin-networking-data:/home/appuser/.linkedin-networking-cli" in readme
