# audit_log

Owner, 2026-11-30 ("Is there something else that would deserve more complex logging? If yes make it."). Append-only records the text decision
log never kept well enough (that file can be edited or deleted):

- `operator_actions`: every owner CLI command that changes something, with its (secret-free) arguments and exit code, written by
  `cli/__main__.py` after the command ran. On this PC the wearer and the maintaining AI look the same, so who ran it is unknown: Claude reviews
  read it (`docs/claude_review.md`), and the weekly review lists the week's commands.
- `bot_downtime`: each stretch the bot was off (the last periodic cycle before a start, to the start) and how many open deadlines moved for it,
  written at start. Deadlines move for downtime (owner, 2026-11-10), so switching the PC off is a lever: the weekly review shows it.

Both are fingerprinted by the tamper watch (`tamper_watch._EXTRA`), so a row removed while the bot is off is noticed. Nothing here is updated or
deleted. Migration 108.
