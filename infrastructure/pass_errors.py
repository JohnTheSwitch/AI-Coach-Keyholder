"""
infrastructure/pass_errors.py

How a background loop logs a pass that failed. Live, 2026-12-02: a Chaster read timeout in the lines pass wrote a 60-line ERROR
traceback twice in one evening, beside real defects. A passing network problem (a timeout or a refused or dropped connection anywhere in
the exception's chain) is now one WARNING line naming its type; anything else keeps the full traceback at ERROR, as before.

Only the log level and length change: the loop still continues and retries exactly as it did.

`log_fallback` (D155, owner 2026-12-10: "Make sure that everything has sufficient logs for you to know what happened") is for an `except` that
answers with a safe default, such as "halted" or "no exemption". Those said nothing, so the default looked like the truth. The first failure
is logged in full, then at most one an hour for the same message, with how many were left out: some of these run every few seconds.
`tests/infrastructure/test_no_silent_errors.py` fails for a broad `except` that neither logs nor raises.
"""

from __future__ import annotations

import logging
import sys
import threading
import time

__all__ = ["log_pass_failure", "log_fallback", "network_problem"]

FALLBACK_EVERY_SECONDS = 3600.0
_fallbacks: dict[tuple[str, str], tuple[float, int]] = {}
_fallbacks_lock = threading.Lock()


def _network_types() -> tuple[type[BaseException], ...]:
    types: list[type[BaseException]] = [TimeoutError, ConnectionError]
    try:
        import requests
        types += [requests.exceptions.ConnectionError, requests.exceptions.Timeout]
    except ImportError:                                  # pragma: no cover - requests is a dependency
        pass
    try:
        import aiohttp
        types += [aiohttp.ClientConnectionError]
    except ImportError:                                  # pragma: no cover - aiohttp is a dependency
        pass
    return tuple(types)


def network_problem(exc: BaseException | None) -> BaseException | None:
    """The first network error in `exc`'s chain (its cause or context, then theirs), or None."""
    types = _network_types()
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, types):
            return exc
        exc = exc.__cause__ or exc.__context__
    return None


def log_fallback(logger: logging.Logger, message: str, *args: object) -> None:
    """Call inside `except` before returning the safe default. Never raises."""
    try:
        key, now = (logger.name, message), time.monotonic()
        with _fallbacks_lock:
            last, left_out = _fallbacks.get(key, (None, 0))
            if last is not None and now - last < FALLBACK_EVERY_SECONDS:
                _fallbacks[key] = (last, left_out + 1)
                return
            _fallbacks[key] = (now, 0)
        log_pass_failure(logger, message + (f" ({left_out} more since the last line)" if left_out else ""), *args)
    except Exception:  # pragma: no cover - a log line never changes the fallback
        pass


def log_pass_failure(logger: logging.Logger, message: str, *args: object) -> None:
    """Call inside `except`: one WARNING line for a network problem, the full traceback at ERROR for anything else."""
    found = network_problem(sys.exc_info()[1])
    if found is not None:
        logger.warning(message + " (network: %s)", *args, type(found).__name__)
    else:
        logger.exception(message, *args)
