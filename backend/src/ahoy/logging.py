from __future__ import annotations

import logging
import re
import sys
import traceback
from typing import Any

from ahoy.config import Settings
from ahoy.github.http import redact

LOGGER_NAMES = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "ahoy")
_STANDARD_ATTRS = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
    "message",
    "asctime",
}

_EXTRA_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"github_pat_[A-Za-z0-9_]+"), "github_pat_[REDACTED]"),
    (re.compile(r"GOCSPX-[\w-]+"), "GOCSPX-[REDACTED]"),
    (re.compile(r"ya29\.[\w.-]+"), "ya29.[REDACTED]"),
    (re.compile(r"1//[\w-]+"), "1//[REDACTED]"),
    (re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*"), "[REDACTED_JWT]"),
    (
        re.compile(
            r"((?:__Host-|__Secure-)?ahoy_(?:sid|preauth|link))(['\"]?\s*[:=]\s*['\"]?)[^;,\s\"']+"
        ),
        r"\1\2[REDACTED]",
    ),
    (
        re.compile(r"(?i)(authorization['\"]\s*:\s*['\"])[^'\"\r\n]+"),
        r"\1[REDACTED]",
    ),
)


def redact_log(text: str) -> str:
    text = redact(text)
    for pattern, repl in _EXTRA_REDACTIONS:
        text = pattern.sub(repl, text)
    return text


UNLOGGABLE = "<unloggable record redacted>"


def _message(record: logging.LogRecord) -> str:
    try:
        return record.getMessage()
    except Exception:
        return f"{record.msg!s} {record.args!r}"


def _scrub(record: logging.LogRecord) -> None:
    record.msg = UNLOGGABLE
    record.args = None
    record.exc_info = None
    record.exc_text = None
    record.stack_info = None
    for name in list(vars(record)):
        if name not in _STANDARD_ATTRS:
            setattr(record, name, "[REDACTED]")


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            self._redact(record)
        except Exception:
            _scrub(record)
        return True

    @staticmethod
    def _redact(record: logging.LogRecord) -> None:
        record.msg = redact_log(_message(record))
        record.args = None
        if record.exc_info:
            if not record.exc_text:
                record.exc_text = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
            record.exc_info = None
        if record.exc_text:
            record.exc_text = redact_log(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_log(record.stack_info)
        for name, value in list(vars(record).items()):
            if name in _STANDARD_ATTRS:
                continue
            if isinstance(value, str):
                setattr(record, name, redact_log(value))
            elif isinstance(value, dict | list | tuple | set | frozenset):
                text = str(value)
                clean = redact_log(text)
                if clean != text:
                    setattr(record, name, clean)


_FILTER = RedactingFilter()
_current = logging.Logger.makeRecord
_original_make_record = getattr(_current, "_ahoy_original", _current)


def _make_record(self: logging.Logger, *args: Any, **kwargs: Any) -> logging.LogRecord:
    record = _original_make_record(self, *args, **kwargs)
    _FILTER.filter(record)
    return record


_make_record._ahoy_wrapper = True  # type: ignore[attr-defined]
_make_record._ahoy_original = _original_make_record  # type: ignore[attr-defined]


def _install_make_record() -> None:
    if not getattr(logging.Logger.makeRecord, "_ahoy_wrapper", False):
        setattr(logging.Logger, "makeRecord", _make_record)  # noqa: B010


class _StderrHandler(logging.StreamHandler):  # type: ignore[type-arg]
    _ahoy_handler = True

    def __init__(self) -> None:
        super().__init__()
        self.setLevel(logging.INFO)
        self.setFormatter(logging.Formatter("%(levelname)s:     %(name)s %(message)s"))
        self.addFilter(_FILTER)

    @property
    def stream(self) -> Any:
        return sys.stderr

    @stream.setter
    def stream(self, value: Any) -> None:
        pass


def _install_ahoy_handler() -> None:
    logger = logging.getLogger("ahoy")
    mine = [h for h in logger.handlers if getattr(h, "_ahoy_handler", False)]
    for stale in mine[:-1]:
        logger.removeHandler(stale)
    if not mine:
        logger.addHandler(_StderrHandler())
    for handler in logger.handlers:
        if getattr(handler, "_ahoy_handler", False):
            handler.filters = [_FILTER]
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        logger.setLevel(logging.INFO)


QUIET_LOGGERS = ("httpx", "httpcore")


def quiet_http_loggers() -> None:
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


quiet_http_loggers()


def install_logging(settings: Settings | None = None) -> RedactingFilter:
    _install_make_record()
    quiet_http_loggers()
    _install_ahoy_handler()
    if settings is not None and settings.ahoy_env == "prod":
        logging.raiseExceptions = False
    for name in LOGGER_NAMES:
        logger = logging.getLogger(name)
        if _FILTER not in logger.filters:
            logger.addFilter(_FILTER)
        for handler in logger.handlers:
            if _FILTER not in handler.filters:
                handler.addFilter(_FILTER)
    last = logging.lastResort
    if last is not None and _FILTER not in last.filters:
        last.addFilter(_FILTER)
    logging.getLogger("ahoy.request").setLevel(logging.INFO)
    return _FILTER
