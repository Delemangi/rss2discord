"""Size-capped rotating log files kept next to the state database."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Final

LOG_DIRECTORY: Final = "logs"
LOG_FILE_NAME: Final = "rss2discord.log"
LOG_FILE_MAX_BYTES: Final = 10 * 1024 * 1024
LOG_FORMAT: Final = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"

logger = logging.getLogger(__name__)


def log_directory(database_path: Path) -> Path:
    """Return the directory that holds log files for a database."""
    return database_path.parent / LOG_DIRECTORY


@contextmanager
def log_files(database_path: Path, *, count: int) -> Iterator[Path | None]:
    """Also write root log records to rotating files while the block runs.

    ``count`` is the number of files kept, the active one included; 0 disables
    file logging. A file that cannot be opened is reported and skipped, so
    logging to files never stops the process.
    """
    if count <= 0:
        yield None
        return
    path = log_directory(database_path) / LOG_FILE_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            path,
            maxBytes=LOG_FILE_MAX_BYTES,
            # Rotation needs at least one backup; with none the file would
            # grow without bound.
            backupCount=max(count - 1, 1),
            encoding="utf-8",
        )
    except OSError as error:
        logger.log(
            logging.ERROR,
            "Log file unavailable (%s); logging to stdout only",
            type(error).__name__,
        )
        yield None
        return
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        yield path
    finally:
        root.removeHandler(handler)
        handler.close()
