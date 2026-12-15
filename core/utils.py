"""Shared helpers: logging, retry with backoff, temp workspaces, slugs, cancellation."""
from __future__ import annotations

import functools
import logging
import logging.handlers
import queue
import re
import shutil
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from typing import Callable, Iterable, TypeVar

T = TypeVar("T")
LOGGER_NAME = "catalog_factory"


class CancelledError(Exception):
    """Raised when the user stops a running batch."""


class QueueLogHandler(logging.Handler):
    """Pushes formatted log records into a queue so the UI thread can display them."""

    def __init__(self, target: "queue.Queue[str]"):
        super().__init__()
        self.target = target

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.target.put_nowait(self.format(record))
        except Exception:  # pragma: no cover - never let logging crash the app
            pass


def setup_logging(log_dir: Path, ui_queue: "queue.Queue[str] | None" = None,
                  level: int = logging.INFO) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    for h in list(logger.handlers):
        logger.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", "%H:%M:%S")
    fh = logging.handlers.RotatingFileHandler(log_dir / "app.log", maxBytes=2_000_000,
                                              backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"))
    logger.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    if ui_queue is not None:
        qh = QueueLogHandler(ui_queue)
        qh.setFormatter(fmt)
        logger.addHandler(qh)
    return logger


def get_logger(child: str | None = None) -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{child}" if child else LOGGER_NAME)


def retry(func: Callable[[], T], *, attempts: int = 3, backoff: float = 2.0,
          exceptions: tuple = (Exception,), label: str = "operation",
          stop_event: threading.Event | None = None,
          no_retry: tuple = ()) -> T:
    """Call ``func`` up to ``attempts`` times with exponential backoff.

    ``no_retry`` exceptions are re-raised immediately (e.g. auth errors, cancellations).
    """
    log = get_logger("retry")
    attempts = max(1, int(attempts))
    last_exc: Exception | None = None
    for i in range(1, attempts + 1):
        if stop_event is not None and stop_event.is_set():
            raise CancelledError("stopped by user")
        try:
            return func()
        except (CancelledError, *no_retry):
            raise
        except exceptions as exc:  # type: ignore[misc]
            last_exc = exc
            if i >= attempts:
                break
            delay = backoff * (2 ** (i - 1))
            log.warning("%s failed (attempt %d/%d): %s. Retrying in %.1fs",
                        label, i, attempts, _short(exc), delay)
            _sleep(delay, stop_event)
    assert last_exc is not None
    raise last_exc


def retrying(**retry_kwargs):
    """Decorator form of :func:`retry`."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return retry(lambda: fn(*args, **kwargs), **retry_kwargs)
        return wrapper
    return deco


def _sleep(seconds: float, stop_event: threading.Event | None) -> None:
    if stop_event is None:
        time.sleep(seconds)
    elif stop_event.wait(seconds):
        raise CancelledError("stopped by user")


def _short(exc: BaseException, limit: int = 240) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text if len(text) <= limit else text[: limit - 3] + "..."


def slugify(text: str, max_len: int = 60) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return (text[:max_len].strip("-")) or "product"


class TempWorkspace:
    """A per-job temporary folder that is removed on exit unless ``keep`` is True."""

    def __init__(self, base: Path, prefix: str = "job_", keep: bool = False):
        base.mkdir(parents=True, exist_ok=True)
        self.path = Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))
        self.keep = keep

    def __enter__(self) -> Path:
        return self.path

    def __exit__(self, *exc) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        if not self.keep and self.path.exists():
            shutil.rmtree(self.path, ignore_errors=True)


def cleanup_stale_temp(base: Path, max_age_hours: float = 12.0) -> int:
    """Remove leftover temp job folders (e.g. after a crash). Returns how many were removed."""
    if not base.exists():
        return 0
    removed = 0
    cutoff = time.time() - max_age_hours * 3600
    for child in base.iterdir():
        try:
            if child.is_dir() and child.name.startswith("job_") and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def as_list(value) -> list[str]:
    """Normalise a str / list / None into a clean list of strings."""
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"[;,\n]|•", value)
        return [p.strip(" -\t") for p in parts if p.strip(" -\t")]
    if isinstance(value, Iterable):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value)]


def safe_format(template: str, values: dict) -> str:
    """``str.format``-like substitution that leaves unknown {placeholders} untouched."""
    def repl(m: re.Match) -> str:
        key = m.group(1)
        if key in values:
            v = values[key]
            return ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)
        return m.group(0)
    return re.sub(r"\{([a-zA-Z0-9_]+)\}", repl, template)
