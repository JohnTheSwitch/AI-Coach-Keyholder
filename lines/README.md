# lines

Brat taming B2 (owner, 2026-11-14; migration 066). Every confirmed incident gets lines:

- **20** for a Warning-level incident (`penalty_warning.recorded`), **40** for one that opens or extends a Penalty Window
  (`extension.decision_recorded`, which now carries `rule_group_id`). One assignment per incident; only incidents confirmed after this
  was deployed (the outbox never replays published events).
- The sentence matches the rule broken (`SENTENCES`; anything new gets "I follow the rules I agreed to.").
- The wearer types them in the bot DM. **Code counts them, no model:** a line counts when it is the sentence exactly, ignoring case, spacing,
  a leading number ("12." / "12)") and the closing full stop. Several per message, across messages; extra lines go to the next open
  assignment, wrong lines are named and don't count. A message with no owed sentence in it is an ordinary message.
- **What waits while lines are open:** the next planned (discretionary) hygiene break (`exemptions/service.py`; the card offers only "It's a
  health need" and "Not now") and, as release debt (roadmap B4), spending a token on a release (`ReleaseGates.release_debt`, a hard veto like
  a Penalty Window; the token is kept). **A health need never waits** (philosophy 3.9), and a read failure holds nothing. Lines hold nothing until he has been told: while their notice still waits in the queue (morning delivery), `open_lines`
  leaves them out (live, 2026-11-30: lines assigned at 05:28 held hygiene at 06:40, before the 07:00 notice).

Table: `line_assignments` (written only by `service.py`). Events: `lines.assigned`, `lines.completed`. The single wearer only (the owner's
notice user); tenants are not wired.

**On paper (owner, 2026-11-14; migration 068).** When Chaster tasks work (the spot checks' setup), lines are handwritten: the oldest owed
sheet becomes a Chaster task "Show: 20 handwritten lines: <sentence>" (photo of the sheet with Chaster's code, community review). Verified ->
done; rejected (or the task taken off the lock) -> still owed, a new sheet is asked for. A sheet waits for Chaster's one task slot (a spot
check or recovery task goes first); once the oldest sheet has waited 3 hours without a task, typing the lines in the DM counts too, so owed
lines never hold hygiene forever. Typed lines otherwise get "Lines go on paper". The community review watch leaves these photos alone.
Chaster's own "Typing Lines" extension is a partner extension: with it on the lock the bot could no longer rewrite the extension list
(hygiene openings, the extension guard, the relock picture), so it is not used.
Owner, 2026-12-06 ("There is a lot of messages from discord that I don't think I need to get"; D131): a sheet going into Chaster or
stepping aside for another task sends no DM (Chaster shows it); the first DM with the sentence and the count stays, and swats keep their
"in Chaster now" DM because their 2 hours start then.


## Swats instead, and the written request (owner, 2026-11-15/16; autonomous queue B1, B2; migration 083)

- **Swats instead (B1):** every lines message has a "Swats instead" button: one light hand swat per two lines (`swats_for`), counted aloud,
  shown as a Chaster task "N light hand swats, counted aloud. Photo of the skin only." (community review). Not submitted within
  `SWATS_WITHIN` (2 hours) of being in Chaster, rejected or taken off: the lines come back unchanged (`mode` reset), never a new incident.
- **Before a release (B2):** the release task is his choice of three: release lines, swats, or a written request, never the one he did for
  the last release (`_release_choices`). Default: lines, or the written request when lines were last. The written request is two DM
  messages of at least `REQUEST_MIN_WORDS` (30) words each, `REQUEST_DISTINCT_WORDS` (15) of them different (a pasted sentence
  repeated doesn't count): why he earned it, then what he will do better; code counts words only. Shorter
  messages are ordinary messages. The "do better" text is shown in the Sunday review a week later (`get_promises_between`).
- `line_assignments.mode` (NULL = lines, 'swats', 'request'), `mode_chosen_at`, `request_why`, `request_better`. Buttons: scope `lines`.

- Fixes 2026-11-16: swats are refused while Chaster tasks are unavailable (they could never be done); typed lines never pay a swats or
  written-request assignment.


## Withdrawn incidents (owner, 2026-11-29; migration 101)

On `incident.withdrawn` the open assignment for that incident closes as `done` with `withdrawn_at` set (never written, he is told), and the
next `paper_tick` takes a sheet still on Chaster off the lock (`lines.sheet_taken_back`).


## Owed lines grow (D221, Claude 2026-12-17; migration 133)

Under the owner's mandate to tighten (he may veto it). On `daily_evaluation.completed` for a day that was not paused (vacation, no lock,
plans): if no line counted that day (`progress_at`: typed lines, a sheet photo sent in for review, a sheet verified, a written request) and
lines he was told about `GROW_AFTER_DAYS` (3) or more days before are still owed, the newest such assignment grows by `GROW_LINES` (10),
at most `GROW_CAP` (20) per assignment (`grown`), and he is told the next morning. Never on a day a health opening or health exemption ran
(`exemptions.service.determine_health_cover_in_transaction`; a read failure grows nothing), never a sheet that is on Chaster now (its task
names the count), never release lines, a request or swats. A day grows once (`line_growth`). The day's window starts at 22:00 UTC the
evening before, so it only ever favours him. Off unless the wiring sets `grow_on` (the owner only; other wearers are not changed).

D234 (2026-12-17): with lines owed, one whole set finished since the last planned hygiene opening earns the next one (`get_set_finished_since`,
read by exemptions). Before, every owed line held planned hygiene. A set dropped for a withdrawn incident earns nothing (D239).


## Plug instead (D238, owner 2026-12-18: "Yes, build it"; migration 135)

A third button on incident lines, next to "Swats instead", for the owner only (`toy` is wired from the obedience module's `ToySessions`):
the Deep Diver in while the bot runs its long-wear pattern (`profile="wear"`, his own level), `PLUG_SECONDS_PER_LINE` (120) of play per line,
at most `MAX_MINUTES` (90) a session (`plug_minutes_for`), so a set over 45 lines takes more than one session.

- The set goes on Chaster as a task ("Plug set: the Deep Diver in for N minutes ... Photo of the plug base only.", community review) with a DM
  and the button "It's in: run it". Pause stops the clock, Stop ends the session; a toy that can't be reached gets "Try again" for the rest.
- **Paid** only for time the toy actually played (`played_seconds`, pauses excluded), and only once the photo is verified: a set paid in
  full is done (`lines.completed`, mode `plug`); what is left over is plain lines again (D320), his to pay as he likes.
- **One session a local day** (`plug_day`, his zone): a second plug set waits in `paper_tick` until tomorrow.
- **Back to lines**, unchanged and never a new incident: a rejected or removed photo (nothing is paid, a running session stops), or no
  session within `PLUG_WITHIN` (24 hours) of the task.
- "plug instead" typed in the DM picks the oldest owed set that isn't in Chaster right now (for sets whose notice came before the button).
- Never for release lines. Plug sets don't grow (D221 grows plain lines only), like swats.
- Columns: `plug_target_seconds`, `plug_seconds`, `plug_finished_at`, `plug_day`; the table was rebuilt only to allow mode `plug`.

D320 (owner, 2026-12-29): several sets in one session. Choosing the plug while another plug set waits (session not begun, under 45 lines) adds the
set to it: `plug_with` points at the lead set, which alone holds the Chaster task and the clock. The task is renewed with the new minutes unless
its photo is already in. Paid smallest set first; a rejected photo brings all of them back; when the lead leaves, the first added set leads.
Plug and swats sets have "write it instead" in the owed-lines answer.

D321 (owner, 2026-12-29): the owed-lines answer has one button, "Pay with the plug" (`lines:plugall`, `_pay_with_plug`; also "plug instead" or
"pay with the plug" in the DM), instead of one per set. It takes the smallest sets first, as many as 90 minutes can pay, into one session; he stops
when he likes and the time it ran pays. Sets beyond those stay plain lines.

D240 (live, 2026-12-19): Claude's `lines-next` puts a chosen owed set on Chaster now (`put_next`); a sheet there with no photo yet steps
aside through `yield_sheet` and comes back in its turn. Used when he has already written a later set by hand.

D241 (live, 2026-12-19): "How many lines do I owe?" (and "what lines do I owe", "my lines", the live typo "hiw", Czech "kolik dlužím řádků") is
answered by `take` from the records, set by set with where each stands (`owed_text`), before any model; the model had said he owed none.

D243 (live, 2026-12-19): `get_lines_owed(core, user_id)` (read-only) feeds the conversation's `lines_owed` context, so the model knows
what he owes and when lines last counted; it had said it kept no count.

D246 (owner, 2026-12-19: "without having access to you"): the owed-lines answer (`owed_message`) numbers the sets and gives each the
buttons "Set N: into Chaster now" (`lines:next`, `put_next`), "plug instead" and "swats instead". Choosing the plug puts the set on Chaster at
once when it can; `paper_tick` also lets a waiting plug set go ahead of a sheet still waiting for its photo. A set he chose is never pushed aside.
