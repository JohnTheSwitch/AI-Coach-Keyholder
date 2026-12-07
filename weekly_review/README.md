# weekly_review

Roadmap slice 5 (owner, 2026-11-13). On **Sunday from 19:00 local** the wearer gets the week in plain facts, written by code from stored
facts: no model, no Trust scores, nothing that judges. It goes through the notification queue, so it never arrives in quiet hours.

What it says:

- **Commitments** (local Monday to Sunday): kept, partly, not kept, never answered, still open; how many were reported outside their time
  (late or too soon, so they did not count) and how many Kept reports were not shown in their spot check.
- **Spot checks** (when they run): passed, not passed, not shown ("I can't show it now" / "I didn't actually do it"), still open.
- **Check-ins and tokens** (Monday to Saturday, from the daily evaluations; Sunday is evaluated after midnight) and vacation days.

Rules:

- A Sunday inside a vacation gets no review; it is recorded as `vacation`, so it is not sent later that evening either.
- Each week is decided once (`weekly_reviews`). A Sunday the bot missed is not sent on Monday.
- `weekly review off` / `weekly review on` / `weekly review`. No settings row means on.
- The single wearer only, wired when the coach is active (`system/weekly_review_wiring.py`); tenants are not wired.

Tables (migration 065, written only by `service.py`): `weekly_review_settings`, `weekly_reviews`.
Events: `weekly_review.turned_on`, `weekly_review.turned_off`, `weekly_review.week_decided`.
Reads only through the owners' readers: `CoachDesk.get_commitments_between`, `ProofChecks.get_checks_between`,
`system.daily_evaluation.get_daily_evaluations`.

Owner, 2026-11-17: the review also goes as a card with a picture of the week (`week_card`: the days and tiles for check-ins, commitments, spot checks, lines and tokens; only what the text says). With its picture it always goes to Discord, as every card does (notifications/delivery.py). See visuals/README.md.


## Tasks off for plans (owner, 2026-11-29; D68)

`plans_between` (obedience's `get_plans_days`) adds "Tasks off for your plans: N (days)". No limit on "I have plans"; this line is how a
pattern stays visible.

## Fixes (owner, 2026-11-29)

The card's day dots never read `clean` (`get_daily_evaluations` did not select it), so every unpaused day showed as missed. Withdrawn lines
no longer count as assigned. Paused days are said as "paused (no lock, vacation or plans)", not "on vacation".

## Training and sleep (owner, 2026-12-05, D115: "Both")

The review said nothing about training or sleep, while no workout had been verified since 17 Nov. Now:

- **Training:** this week's sessions as done, moved or excused (plans, an exemption, no free time, health) and missed, plus the total done
  over the last 6 weeks (`TRAINING_WEEKS`). An optional short session that was not done is not counted. Read with
  `obedience.service.get_training_outcomes`.
- **Top weights:** lifts logged (`log ...`) on at least two days in those weeks, at most three, main lifts first
  (`training.service.get_top_weights`).
- **Sleep:** the week's average score with the best and the lowest night (`health_data.service.get_sleep_nights`; Apple's own score when he
  sent the screenshot).
- **On the card:** stacked bars per week, small line charts of the top weights, and the week's Sleep Score bars (`visuals/cards.py`).

Nothing about Trust, tokens or the release. The readers are wired in `system/plans_wiring.py`, for the owner and for other wearers.

## Less noise (inspection and D140, 2026-12-07)

- Owner commands are grouped: "claude x21 (Tue 1 Dec, Wed 2 Dec)" instead of one entry per use.
- No "Spot checks: none this week." line (they are dormant by his choice).
- Downtime ("Outside quiet hours"): only the minutes the bot was off outside his quiet hours count (`Ports.quiet`, 5-minute steps), plus any
  stretch that moved a deadline; his PC sleeping overnight is not reported.
