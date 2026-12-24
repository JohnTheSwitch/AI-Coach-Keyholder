# health_break

A health break (D290, owner 2026-12-23: "turn off everything for me until it's better"): while something hurts, the demanding parts stop and
the days still count.

- Off: obedience tasks, workouts, spot checks, recovery chores, photo and text check-ins, temptations, protocol duties, a new sheet of lines, and
  owed lines don't grow. The training streak neither grows nor breaks.
- Owed lines don't hold a release, and no workout or release lines are needed for it (D292); the owed lines are all still owed afterwards.
- On: the morning report (it also asks how it is), so a clean day still counts towards a token. The lock, penalties and every safety path are untouched.
- Started only by Claude's command `health-break-start` (never from the chat: days would count for nothing). It lasts 7 days.
- A day before the end the bot asks "still hurts" or "better"; "still hurts" gives 7 more days, no answer ends it.
- "My neck is better" ends it at once. The same words inside a longer message get a question with the two buttons, never a guess.
- Owns `health_breaks` (migration 148). Events: `health_break.started`, `health_break.extended`, `health_break.ended`.
