"""Small, shared primitives for owner-only application state."""

import logging
import os
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)


def restrict_permissions(path: Path, mode: int) -> None:
    """Best-effort chmod for platforms/filesystems that support POSIX modes."""
    try:
        path.chmod(mode)
    except OSError as exc:
        logger.warning("Could not restrict permissions on %s to %o: %s", path, mode, exc)


def ensure_private_directory(path: Path) -> Path:
    """Create ``path`` and make an existing or new directory owner-only."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    restrict_permissions(path, 0o700)
    return path


def write_private_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Write text atomically without ever publishing a world-readable file."""
    ensure_private_directory(path.parent)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600,
    )
    try:
        with os.fdopen(descriptor, "w", encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        restrict_permissions(path, 0o600)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
