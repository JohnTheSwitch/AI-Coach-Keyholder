import sys

from cli.main import main


def _record(argv: list[str], code: int) -> None:
    """Owner, 2026-11-30: every owner command that changes something goes into the audit log (audit_log/service.py). Never fails the command."""
    try:
        from audit_log.service import record_operator_action
        from core.config import Config
        from infrastructure.clock import SystemClock
        from infrastructure.database import Database as CoreDatabase
        record_operator_action(CoreDatabase(Config.load().db_path), argv=argv, exit_code=code, now=SystemClock().now())
    except Exception:
        pass


_argv = sys.argv[1:]
try:
    _code = main(_argv)
except SystemExit as stop:
    _code = stop.code if isinstance(stop.code, int) else 2
_record(_argv, _code if isinstance(_code, int) else 1)
sys.exit(_code)
