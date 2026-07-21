"""Application logging setup.

``configure_logging`` installs a single stdout handler on the root logger and
should be called once at startup (from the app lifespan). ``get_logger`` is the
thin accessor the rest of the codebase uses to obtain named loggers.
"""

from __future__ import annotations

import logging
import sys

_LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S%z"


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging with a stdout handler.

    Safe to call more than once: existing handlers are cleared first so
    reloads (e.g. uvicorn ``--reload``) do not stack duplicate handlers.
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(fmt=_LOG_FORMAT, datefmt=_DATE_FORMAT))

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())


def get_logger(name: str) -> logging.Logger:
    """Return a named logger; use ``__name__`` at the call site."""
    return logging.getLogger(name)
