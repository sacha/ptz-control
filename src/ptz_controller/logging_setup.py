"""Logging to stderr, or to the journal when systemd started this process."""

from __future__ import annotations

import logging
import os


class StructuredFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage().replace("\n", " ")
        line = f"level={record.levelname} logger={record.name} msg={message}"
        if record.exc_info:
            line = f"{line} exc={self.formatException(record.exc_info).replace(chr(10), ' | ')}"
        return line


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    handler = _handler()
    handler.setLevel(level)
    root.addHandler(handler)


def _handler() -> logging.Handler:
    # systemd sets JOURNAL_STREAM on services. Using JournalHandler then avoids
    # a second copy from stderr, and keeps fields structured in journald.
    if os.environ.get("JOURNAL_STREAM"):
        try:
            from systemd.journal import JournalHandler

            return JournalHandler(SYSLOG_IDENTIFIER="ptz-controller")
        except Exception:
            pass
    handler = logging.StreamHandler()
    handler.setFormatter(StructuredFormatter())
    return handler
