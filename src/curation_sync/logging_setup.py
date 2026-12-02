"""File + console logging with verbosity levels and token redaction (SPEC §7).

Default run: the file gets WARNING+ plus records logged with ``extra=ALWAYS``
(exactly the start and end lines). The console gets WARNING+ only, and never
tracebacks. ``-v`` lowers both to INFO, ``-vv`` to DEBUG.
"""

from __future__ import annotations

import logging
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "curation_sync"
ALWAYS = {"always": True}        # pass as extra= to force a record into the file log
FILE_ONLY = {"file_only": True}  # pass as extra= to keep a record (e.g. traceback) off the console
REDACTED = "***REDACTED***"
FILE_FORMAT = "%(asctime)s | %(levelname)s | %(run_id)s | %(module)s | %(message)s"
CONSOLE_FORMAT = "%(levelname)s: %(message)s"


def new_run_id() -> str:
    return uuid.uuid4().hex[:8]


def level_for(verbosity: int) -> int:
    if verbosity >= 2:
        return logging.DEBUG
    if verbosity == 1:
        return logging.INFO
    return logging.WARNING


class RedactingFormatter(logging.Formatter):
    """Masks secrets in the fully formatted line, including tracebacks."""

    def __init__(self, fmt: str, secrets: list[str], include_exc: bool = True) -> None:
        super().__init__(fmt)
        self._secrets = [s for s in secrets if s]
        self._include_exc = include_exc

    def format(self, record: logging.LogRecord) -> str:
        if self._include_exc:
            text = super().format(record)
        else:
            saved = record.exc_info, record.exc_text, record.stack_info
            record.exc_info = record.exc_text = record.stack_info = None
            try:
                text = super().format(record)
            finally:
                record.exc_info, record.exc_text, record.stack_info = saved
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        return text


class _RunIdFilter(logging.Filter):
    def __init__(self, run_id: str) -> None:
        super().__init__()
        self.run_id = run_id

    def filter(self, record: logging.LogRecord) -> bool:
        record.run_id = self.run_id
        return True


class _ThresholdFilter(logging.Filter):
    def __init__(self, threshold: int, allow_always: bool, allow_file_only: bool) -> None:
        super().__init__()
        self.threshold = threshold
        self.allow_always = allow_always
        self.allow_file_only = allow_file_only

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "file_only", False) and not self.allow_file_only:
            return False
        if self.allow_always and getattr(record, "always", False):
            return True
        return record.levelno >= self.threshold


def setup_logging(
    verbosity: int,
    log_file: Path | None,
    run_id: str,
    secrets: list[str] | None = None,
    console: bool = True,
) -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    threshold = level_for(verbosity)
    logger.setLevel(min(threshold, logging.INFO))
    logger.propagate = False
    secrets = secrets or []

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
        fh.addFilter(_RunIdFilter(run_id))
        fh.addFilter(_ThresholdFilter(threshold, allow_always=True, allow_file_only=True))
        fh.setFormatter(RedactingFormatter(FILE_FORMAT, secrets))
        logger.addHandler(fh)

    if console:
        ch = logging.StreamHandler()
        ch.addFilter(_RunIdFilter(run_id))
        ch.addFilter(_ThresholdFilter(threshold, allow_always=False, allow_file_only=False))
        ch.setFormatter(RedactingFormatter(CONSOLE_FORMAT, secrets, include_exc=False))
        logger.addHandler(ch)

    return logger


def add_secret(logger: logging.Logger, secret: str) -> None:
    """Register a secret learned after setup (e.g. token loaded from config)."""
    if not secret:
        return
    for handler in logger.handlers:
        fmt = handler.formatter
        if isinstance(fmt, RedactingFormatter) and secret not in fmt._secrets:
            fmt._secrets.append(secret)
