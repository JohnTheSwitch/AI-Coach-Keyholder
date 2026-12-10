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
        import logging
        logging.getLogger("ai_coach_keyholder.cli").exception("The command could not be recorded in the audit log.")


def _open_logs(argv: list[str]) -> None:
    """D155 (owner, 2026-12-10): what a command decided reaches logs/decisions.log like the bot's own decisions, and cli.log names every command."""
    try:
        import logging
        from pathlib import Path

        from audit_log.service import clean_argv
        from infrastructure.decision_log import CLI_LOGGER, install_cli_files
        install_cli_files(Path(__file__).resolve().parents[1] / "logs")
        logging.getLogger(CLI_LOGGER).info("Command: %s", " ".join(clean_argv(argv)))
    except Exception as exc:
        print(f"The command could not be logged ({type(exc).__name__}); it runs anyway.", file=sys.stderr)


def _close_logs(code: int) -> None:
    import logging

    from infrastructure.decision_log import CLI_LOGGER
    logging.getLogger(CLI_LOGGER).info("Exit code %s.", code)


_argv = sys.argv[1:]
_open_logs(_argv)
try:
    _code = main(_argv)
except SystemExit as stop:
    _code = stop.code if isinstance(stop.code, int) else 2
except Exception:
    import logging
    logging.getLogger("ai_coach_keyholder.cli").exception("The command failed.")
    raise
_close_logs(_code)
_record(_argv, _code if isinstance(_code, int) else 1)
sys.exit(_code)
