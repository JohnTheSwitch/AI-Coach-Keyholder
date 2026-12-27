# training_only

Training-only mode (D255, owner 2026-12-20, idea 11; step 7 of the approved order): while he is unlocked, only the training plan keeps running.

**He is left alone (D310, owner 2026-12-27: "Let me be when I'm unlocked").** While it runs, `notifications/queue.py` queues nothing the bot would start
by itself (`LEFT_OUT_WHILE_UNLOCKED`: summaries, reviews, reminders, sessions, her first message, notes from Claude), and nothing of it comes later.
Answers to him, open questions with a deadline and anything about another wearer still come. A health break's question waits for the relock.

- **Starts by itself** once the lock search has found no lock of his for 30 minutes (`known_unlocked`, the signal that already pauses
  check-ins; the 30 minutes keep a lock swap from counting). **Ends at relock.** `training only off` (features) keeps it from starting.
- **Training:** the plan's sessions are kept without telling him, due by the end of free time; a screenshot of
  the finished workout in his app verifies one (D199). Missed: skipped as `missed_unlocked`, no incident, and it doesn't break a ratchet
  week. A Sleep Score, Duolingo or log message he sends counts as always.
- **Off:** erotic tasks, check-ins and the lock rules (with no lock they already wait), tease rewards (blocked while it runs).
- **Frozen:** a running penalty window (freeze reason `training_only`, migration 143 rebuilt `freeze_periods` for its CHECK) resumes at
  relock; owed lines don't grow (unlocked days are paused days).
- At the end: a DM (with the workouts he did, if any) and an effect line. Table `training_only_periods`; events
  `training_only.started`, `training_only.ended`. His install only.
