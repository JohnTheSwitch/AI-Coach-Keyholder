"""Live, 2026-12-02: a Chaster read timeout in a background pass is one warning line, not an ERROR traceback; real defects keep it."""
from __future__ import annotations

import logging
import pathlib
import re

import requests

from infrastructure.pass_errors import log_pass_failure, network_problem


class ApiError(RuntimeError):
    pass


def _raise_wrapped() -> None:
    try:
        raise requests.exceptions.ReadTimeout("Read timed out.")
    except requests.exceptions.ReadTimeout as exc:
        raise ApiError("Network error contacting Chaster's lock endpoint.") from exc


def test_a_wrapped_timeout_is_one_warning_line(caplog) -> None:
    log = logging.getLogger("test.pass_errors")
    with caplog.at_level(logging.WARNING, logger="test.pass_errors"):
        try:
            _raise_wrapped()
        except Exception:
            log_pass_failure(log, "The %s pass failed; it continues.", "lines")
    [record] = caplog.records
    assert record.levelno == logging.WARNING and record.exc_info is None
    assert record.getMessage() == "The lines pass failed; it continues. (network: ReadTimeout)"


def test_a_real_defect_keeps_its_traceback(caplog) -> None:
    log = logging.getLogger("test.pass_errors")
    with caplog.at_level(logging.WARNING, logger="test.pass_errors"):
        try:
            {}["missing"]
        except Exception:
            log_pass_failure(log, "The pass failed; it continues.")
    [record] = caplog.records
    assert record.levelno == logging.ERROR and record.exc_info is not None


def test_what_counts_as_a_network_problem() -> None:
    assert isinstance(network_problem(TimeoutError()), TimeoutError)
    assert isinstance(network_problem(ConnectionRefusedError()), ConnectionRefusedError)
    assert network_problem(ValueError("x")) is None and network_problem(None) is None


def test_every_background_pass_uses_it() -> None:
    """A pass that 'continues' or 'will retry' logs through log_pass_failure, so a timeout never writes a traceback again."""
    root = pathlib.Path(__file__).resolve().parents[2]
    pattern = re.compile(r'logger\.exception\("[^"]*(pass|loop)[^"]*(continues|retry|go on|stay)')
    offenders = [f"{p.relative_to(root)}:{i}" for p in root.rglob("*.py")
                 if "tests" not in p.parts and ".git" not in p.parts and "hive_mind_receiver" not in p.parts
                 for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1) if pattern.search(line)]
    assert offenders == []
