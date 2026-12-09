# learning

D148 (owner, 2026-12-08): "I said no studying tasks because I never studied for school, but that's why my grades in German classes started
falling down and therefore I decided to download Duolingo. I am currently on streak 8 and would be eager to incorporate it into the system."
His choices: **+0.05 a day** toward the next token, **nothing lost** on a day without it, **a reminder at 20:00**.

- `duolingo.py`: only writer of `duolingo_days` (migration 117). A screenshot of his Duolingo streak in a DM is read by the local vision
  model (the Sleep Score reader with its own prompt, `system/sleep_photo_wiring.ollama_reader`); code decides what counts:
  - a Duolingo screen with the streak number, its flame not grey;
  - one day a day (his local date);
  - a new streak: higher than the last counted one by at most the days since (a streak freeze adds nothing, so less is fine), or a fresh
    start (1 or 2) after a gap. An old screenshot sent again shows an old number and is refused.
- `get_duolingo_done(core, user_id, local_date)`: read-only, for the daily evaluation, which adds `DUOLINGO_BONUS` as an earned bonus
  (`DayFacts.learning`, never scaled by the caged share).
- The reminder: from 20:00 local, once, queued (quiet hours hold it), when today's screenshot hasn't come; taken back when it arrives, and a
  reminder from an earlier day is never sent (also checked at start-up, before the dispatcher runs).
- Pictures in a DM go to the Sleep Score reader first, then here; a picture neither recognises is handled as usual.

Deliberately not built: any consequence for a missed day (his choice: "Nothing lost").

## Other wearers (D150, owner 2026-12-08)

"Make it a feature that is able for other users too." `duolingo` is a feature switch (`features/service.py`): on for the owner unless he
switches it off, off at the start for another wearer (`duolingo on`). Off means a screenshot is handled as an ordinary message and no
reminder is sent (a waiting one is taken back). Each wearer's screenshots, days and reminders live in their own database
(`system/tenant_factory._duolingo`), and the +0.05 comes through their own daily evaluation.
