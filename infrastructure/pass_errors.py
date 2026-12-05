"""
infrastructure/pass_errors.py

How a background loop logs a pass that failed. Live, 2026-12-02: a Chaster read timeout in the lines pass wrote a 60-line ERROR
traceback twice in one evening, beside real defects. A passing network problem (a timeout or a refused or dropped connection anywhere in
the exception's chain) is now one WARNING line naming its type; anything else keeps the full traceback at ERROR, as before.

Only the log level and length change: the loop still continues and retries exactly as it did.
"""

from __future__ import annotations

import logging
import sys

__all__ = ["log_pass_failure", "network_problem"]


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


def log_pass_failure(logger: logging.Logger, message: str, *args: object) -> None:
    """Call inside `except`: one WARNING line for a network problem, the full traceback at ERROR for anything else."""
    found = network_problem(sys.exc_info()[1])
    if found is not None:
        logger.warning(message + " (network: %s)", *args, type(found).__name__)
    else:
        logger.exception(message, *args)
