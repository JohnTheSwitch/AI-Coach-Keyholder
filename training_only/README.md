# training_only

Training-only mode (D255, owner 2026-12-20, idea 11; step 7 of the approved order): while he is unlocked, only the training keeps going.

- **Starts by itself** once the lock search has found no lock of his for 30 minutes (`known_unlocked`, the signal that already pauses
  check-ins; the 30 minutes keep a lock swap from counting). **Ends at relock.** `training only off` (features) keeps it from starting.
- **Training:** the plan's sessions come in a DM ("Today's training (training-only mode ...)"), due by the end of free time; a screenshot of
  the finished workout in his app verifies one (D199). Missed: skipped as `missed_unlocked`, no incident, and it doesn't break a ratchet
  week. Sleep Score, Duolingo, the training log and conversation go on as always.
- **Off:** erotic tasks, check-ins and the lock rules (with no lock they already wait), tease rewards (blocked while it runs).
- **Frozen:** a running penalty window (freeze reason `training_only`, migration 143 rebuilt `freeze_periods` for its CHECK) resumes at
  relock; owed lines don't grow (unlocked days are paused days).
- At the end: a DM ("you did 1 of 2 training sessions") and an effect line. Table `training_only_periods`; events
  `training_only.started`, `training_only.ended`. His install only.
