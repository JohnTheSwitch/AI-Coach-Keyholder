# evening_summary

The evening summary (D250, owner 2026-12-20, idea 15; step 2 of the approved order after the effect lines).

- At 21:00 (his time) one message, "Your day": **What it led to** (today's effects record, by cause), **Still open** (an unanswered
  "Are you alone?" question, D289; today's tasks not done with their deadline, owed lines, a cage that is off and until when), **Tomorrow** (the planned training session), and **Also
  today** (the routine notices that waited for it).
- Routine notices without a deadline or a button wait for it instead of coming one by one: penalty window running again, Supervision Mode,
  relock-photo rule, release-token forecast, warnings, a token earned back, milestones, and small effect lines (a Trust area rising for
  a reason). One made after 21:00 goes at once. If the summary didn't run (bot down), they go out at 21:05 as before.
  (`notifications.queue.set_deferral`, `take_folded_in_transaction`.)
- Everything with a deadline or a button still comes on its own, on time. Incident effect lines still come at once.
- Sent once a day (`evening_summaries`, migration 138); event `evening_summary.sent`. Owner only for now.
