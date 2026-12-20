# ratchet

The strictness ratchet (D254, owner 2026-12-20, idea 12 in his own design; step 6 of the approved order).

**Weeks.** Monday to Sunday, decided on Monday at 03:00 (his time). From the first week (Monday 21 Dec 2026) they alternate:
- **add week:** not clean -> one step added; clean -> nothing;
- **rest week:** clean -> one step removed; not clean -> nothing.
A week with every evaluated day paused (no lock, vacation) doesn't count. Steps are kept at a release (his answer). 0-8 steps.

**Clean** (his answers): no serious confirmed incident; at most one minor (`MINOR`: missed task, unanswered question, a first missed or
insufficient check-in, a late status report, a missing relock photo, a late relock), two when a short training session was verified that
week. Every planned full session verified, or off for health or an exemption. One off for plans counts when the training plan's make-up
fell in the same week and was verified, or fell outside the week (no free day was left). Missed and not made up by Sunday breaks the week.

**Steps** (mildest first; the last added is removed first), each applied by its own module from the level (`get_ratchet_level`):
1. a stricter tone (application/service.py adds `RATCHET_TONE` to the model's context);
2. one more photo check-in a week (supervision/checkins.py);
3. sets of lines 10 lines longer (lines, `RATCHET_EXTRA_LINES`);
4. 20 % less time to answer check-ins (60 -> 48 minutes; photo check-ins keep their 2 hours for privacy);
5. a photo check-in every day;
6. one more obedience task every day (the optional task comes daily and is mandatory, no Skip);
7. hygiene openings 10 minutes shorter, never under 20 (infractions/hygiene.py `policy_for`);
8. one planned hygiene opening fewer a week, never under 3. Health openings are never touched.

Never health, plans, lock time or the release. Each week gets an effect line ("Week 21-27 Dec (add week): not clean -> ratchet step 1
added ... (now 1/8) . 1 serious incident") and the evening summary says what this week can do. Tables `ratchet_state`, `ratchet_weeks`
(migration 142); event `ratchet.week_decided`. His install only.

Replay of the 4 weeks to 20 Dec (23 Nov as the first add week): no week clean, step 2 by now.
