"""Logging security regressions."""

import logging
import stat

import pytest

from utils.logging import PrivateRotatingFileHandler


@pytest.mark.unit
def test_rotating_log_files_are_owner_only(tmp_path):
    path = tmp_path / "application.log"
    handler = PrivateRotatingFileHandler(
        path,
        maxBytes=12,
        backupCount=1,
        encoding="utf-8",
    )
    try:
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "sensitive", (), None)
        handler.emit(record)
        handler.emit(record)
    finally:
        handler.close()

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    backup = path.with_suffix(".log.1")
    assert backup.exists()
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
