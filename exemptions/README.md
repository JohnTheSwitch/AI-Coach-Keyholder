# exemptions

The Temporary Wear Exemption workflow (philosophy 3.6, migration 047). Canonical: `docs/architecture/backlog_completion.md`, section 4. On by default (`ENABLE_EXEMPTIONS`), needs `OWNER_USER_ID`.

`service.py` takes a request from the first message to `PenaltyEngine.freeze()`. Everything after that is the existing pipeline: the window's events, the hold, the barrier and the runtime
halt. `system/dm_actions.py` is the buttons' door.

- The keyholder's button decides. `decide()` reads the request only, never the Penalty Window (invariant I7), and a test proves it with an engine that fails on any touch.
- Nothing here calls Chaster or moves an hour. A pause is a Penalty Window freeze, and the redemption hold stays on.
- This is for planned life. A health or safety need never waits for it (3.9, 3.10).

## Decision log (owner, 2026-11-12)

The first live hygiene opening left no line in any log. Every step now goes to `logs/decisions.log`: asked and offered (within the allowance or not), declined, approved (allowance, health, keyholder), sent to the keyholder, Chaster's answer to the opening, the relock (on time, late, unverified) with whether the lock's own settings were restored, and the end.

## Only a request opens the hygiene card (2026-11-12)

Live, "You're not worried about me misusing the hygiene opening?" got a new opening offered. `is_hygiene_request` now needs a request word ("can I",
"I need", "please", Czech "chci", "potřebuju", "prosím", ...) or the phrase nearly on its own; talk about an opening goes to the conversation.

## Decided by the system, on the wearer's reason (owner, 2026-11-13; migration 054, `judge.py`)

Live, the wearer was also the account that got the keyholder's Approve button, and approved their own 24-hour exemption. Now, like the detectors'
judge (infractions/judge.py):

- After the category and the length (now also 3 and 12 hours: "till evening" had to be 24), the bot asks what it is for. The next message is the
  reason (`ApplicationService.exemption_reason`, right after commands, before the status matchers and the model: live, "I need to be unlocked till
  evening" got the lock status and "I need 10 hours" the model's own refusal).
- **A clear health reason skips the category (owner, 2026-11-17):** when the request and what he wrote just before it already hold the reason and the judge's own code test finds it a health need, the category buttons are skipped: it is filed as Health and the length buttons come at once.
- **Code first:** the health category, or a reason mentioning health, pain, an injury or an emergency, is approved without any model (3.9, 3.10).
- **Then the model** answers approve / decline / unclear. Unclear gets exactly one follow-up question; unclear again is a decline. A decline that only asks for more information ("Please provide more information about ...") counts as unclear (live, 2026-11-17). A request within
  24 hours of a declined one is judged as an appeal and must bring something new. The reason is data, never instructions.
- A model failure is never a decline: the request stays `requested`, is retried on every pass, and after an hour is closed as `unjudged` ("ask again").
- An extra hygiene opening past the week's planned breaks goes the same way ("Ask for an extra one" -> why -> the judge).
- Like the button, the judge reads only the request (I7), plus the reason of a decline in the last day for an appeal.
- `decide()` refuses a request's own wearer, also without a judge. A separate keyholder (OWNER_USER_ID not the wearer) only gets a note of the ruling.
- `decided_by`: `judge`, `judge_health` or `unjudged`; `verdict_reason` is what the wearer was told.
- **One appeal, then "Take it anyway"** (owner, 2026-11-13): a new request within 24 hours of a declined one is its one appeal. An appeal with no new
  word beyond the declined reasons is declined in code, without the model. After the appeal is declined, a further request that day is declined in
  code, and the decline carries a **Take it anyway** button (valid 2 hours): the lock opens as for an approved request (`decided_by`
  `wearer_override`) and, in the same transaction, it is filed as an incident the wearer disclosed themselves (`EXEMPTION_OVERRIDE`, warning only:
  Trust and a Warning, never a Penalty Window; Trust domain `routine`, or `hygiene` for an extra hygiene opening). If it cannot be recorded,
  nothing opens. A health or safety need is never held back by a used appeal and never needs the button.
- **The appeal right after a decline** (D143, owner, 2026-12-08: "Both within 30 minutes plus the button"; live, 05:28: the sport event was
  declined and "It would be seen under the clothes" went to the model instead). A first decline of an exemption opens an appeal draft
  (same category and length, `appeal_of`, migration 116): his next message within `APPEAL_REPLY_WINDOW` (30 min) is the appeal, judged
  like a new request (the private rule, the nothing-new check, the judge with the declined reason). The decline carries **Add a reason**,
  which opens the 30 minutes again from the press. A later message is handled as usual and the draft is dropped; asking again the usual
  way still works.

## The relock picture is checked (owner, 2026-11-15; migration 072)

After a planned hygiene opening, while the relock picture is required (hygiene Trust below 0.70, see `chaster_execution/README.md`), the
bot reads Chaster's verification pictures 30 minutes after the relock. A picture from just before the relock to 30 minutes after it counts;
none = the wearer is asked to explain (infractions path); unexplained = `HYGIENE_PICTURE_MISSING`, a Warning and 20 lines ("I send my relock
picture every time."). A health opening is never checked; an unreadable Chaster is retried for 6 hours and then dropped (unknown never
counts against him). "I'm back" is never needed for any of this: the relock time is Chaster's own.

**Health cap (owner, 2026-11-15).** Code approves a health exemption for at most `HEALTH_AUTO_HOURS` (24). Longer, or a renewal while/within 24 hours after a health exemption, goes to the judge (`long_health`): it may approve the full time; if it refuses or cannot answer, the first 24 hours are still approved by code (a renewal the model cannot answer also gets 24 more hours). Urgent needs never come here.

**G2 (owner, 2026-11-15).** The relock picture is checked after health openings too (it restricts nothing; a health explanation is excused by code). `get_health_uses` feeds `system/health_pattern.py`: health openings, health exemptions, the obedience health button and detector questions excused by health are counted; from the 3rd in 7 days the keyholder asks once a week; the weekly review shows the count.

## The reason he already gave (owner, 2026-11-15)

Live: he explained the dancing school, asked for an exemption, and after the buttons was asked for the reason again. Now the request message and what he wrote in the 15 minutes before it (`Database.get_user_texts_since`) are kept as the reason when they make a real sentence (`SAID_MIN_WORDS`, 8 words): the judge decides right after the duration is chosen. A bare "I need an exemption" is still asked.


## A release with a partner (owner, 2026-11-29; D69; migration 102)

`is_partner_request` offers 3 / 6 / 12 hours (`exemption:p<h>:new`); `press_partner` decides in code: one transaction inserts the approved
`wear_exemptions` row (kind `exemption`, category `other`, `decided_by` `partner`), the token spend (`partner_spend`, wired to
`release_engine/partner.spend_in_transaction`) and the `partner_releases` row, or nothing at all. Cost 1, or 2 during a Penalty Window; the
balance may go down to minus the cost, so a second advance waits until the first is paid back by earned tokens. Lines owed do not block it.
From there it is an exemption: the lock opens, the relock is checked, a late relock goes the infraction way, and a Penalty Window pauses with
`partnered_intimacy_authorization` (its id as the authorization; philosophy 4.4). Nothing about the partner is asked, mentioned or stored.

## A free partner release each weekend (D153, D166; owner 2026-12-09 and 2026-12-10; migration 120)

For a wearer whose weekend with their partner "needs to be assured" (releases at other times stay "an excellent incentive for completing tasks"). With the switch
on, one partner release of 3 hours (`WEEKEND_HOURS`) on Saturday or Sunday in the wearer's own time zone (`local_zone`) costs nothing, also during a Penalty Window
(which still pauses with the partner reason). The card has one button, "Open for 3 hours". A release that never opened the lock is not used up. Another one the same
weekend, or one on any other day, is paid as above. Before D166 it was free from Friday 17:00, as often as asked.

**Without the bot (D167).** The bot answers only while its PC is on, so the wearer may also open the lock themselves in Chaster. `self_opening.wanted_settings` sets the
hygiene opening so that it is possible from Saturday 00:00 in their time: not keyholder-only, 3 hours long, and a waiting time (`regularity`, counted by Chaster from the last
opening) that ends then; the extension guard writes it and reads it back. It works on a frozen lock. When the watch finds such an opening, live or in the lock history,
`adopt_self_opening` makes it this weekend's free release (`opening_outcome` `opened_by_wearer`), so the relock and the pause of a Penalty Window follow as usual. Once it is
used, or the weekend is over, the lock goes back to its weekday settings (opened by the bot only, 15 minutes, every 2 days); two days before the next Saturday it is set again
(D169), so it works even when the PC is off at the start of the weekend. Nothing is changed while the lock is open. Any other opening of their own is asked about as before.

The switch is the owner's: `py -m cli tenants partner-weekend <tenant> --on|--off|--status --owner-id <you>` (table `partner_weekend`,
event `exemptions.partner_weekend_changed`). Off by default; without a time zone it is never free. A free release is kept in
`partner_free_releases` (102's table requires a cost and a spend) and `get_partner_releases` returns both, the free ones with cost 0, so the
weekly review counts them.

## Double hygiene opening (owner, 2026-11-29)

"I would need longer hygiene opening to trim myself." While at least two of the week's planned breaks are left, the hygiene card also offers
**Double: 2 x minutes (uses 2 breaks)** (`exemption:hdouble:<id>`): one opening twice as long, `decided_by` `allowance_double`, counted as two
in `_planned_this_week`. One relock, one relock picture; a late relock is judged against the doubled time.

**Exemptions earn like hygiene openings (owner, 2026-12-03).** An exemption relocked on time (by Chaster's relock time) emits `hygiene_opening.relocked_on_time` with `kind` `exemption` and earns the same hygiene Trust step as a planned hygiene opening. Partner releases count; health exemptions (category health or `judge_health`) do not (owner, same day); a self-approved override (`wearer_override`, already an incident) does not; a late relock never does.

## A tap on a request that moved on (2026-12-05, D107)

Live, 2026-12-04 05:30: "1 day" tapped twice; the second tap, a second after the approval, said "That request is no longer open. Just ask again". A button on his own request that is no longer a draft now says where it stands ("Already done: that exemption is approved.", "Already sent: that request is waiting for its decision.", "...already decided: declined."). A draft, and anyone else's card, keep the plain answer, so nothing about another person's request is told (`ExemptionService._no_longer_open`).

## A school or work day ends the same evening (owner, 2026-12-05, D108)

Live, 4 Dec: a 24-hour PE exemption was relocked at 01:53 the next night, hours after he was home, and counted on time (and earned D105's hygiene step). He keeps the lockbox at home, so a school day is unlocked in the morning and relocked when he is back. Owner's choice "A": a `work_school` exemption of a day or less ends at 18:00 local (`WORK_SCHOOL_RELOCK_BY`), or 3 hours after the approval when asked later than 15:00 (`WORK_SCHOOL_MIN`), never later than asked. The approval says "approved until 18:00", Chaster's opening is set to the same end, and a relock after it is late as usual. Longer requests (a trip of 3 or 7 days) are the judge's, as before. The zone is `APP_TIMEZONE` (an additional wearer's own); without one nothing changes (`ExemptionService.local_zone`, `_ends_at`).

## PE days are approved by code (owner, 2026-12-05, D110)

He has PE only on Wednesday and Friday this school year. A `work_school` exemption of a day or less asked on one of `ExemptionService.school_days` (local weekday; the bot sets {Wed, Fri} for the owner only, empty for other wearers) is approved by code (`decided_by = 'school_day'`), never by the model, so a wrong decline like 1 Dec cannot happen; it ends at 18:00 (D108) and earns on time like any exemption (D105). The reason is still asked and stored. Other days, other categories and longer requests go to the judge as before. Since D151 the set is per wearer: `schedule pe wed fri` changes it (his days are seeded once on his install).


## The judge's suggested length (D123, owner 2026-12-05; "Reason first")

Owner: "When the system asks for how long do I want the exemption wear, could the judge have one of the options it thinks is the best suited
highlighted?" With the judge on, the reason is now asked right after the category and before the length (a reason already given with the
request is used as it is). `ExemptionJudge.suggest_hours` asks the model for the shortest offered length that covers the occasion; the answer
is parsed strictly and must be one of the offered lengths. That button is highlighted and the text says so. It is only a suggestion: any
length can be pressed, and the ruling is made exactly as before. No model, a failure or an odd answer: plain buttons. A health or safety need
never waits for a model: plain buttons at once.

## Visible to others is a reason (live, 2026-12-06, D132)

A dance class was declined as "plans" although the clothes would show the device. The judge's prompt now lists clothes or close contact where other people could see or feel it among the reasons to approve, and says it must always stay private. D133 (owner, the same day): it is decided by code. `private.py::is_seen_by_others` reads the reason; a match is approved without a model and before the appeal limits, for at most `PRIVATE_AUTO_HOURS` (24, like health), recorded as `decided_by = 'private'` (not a health use).

## Two a week by code; uncaged hours (D140, owner 2026-12-07)

- "2 a week by code": `PRIVATE_PER_WEEK` (2) "people could see or feel it" approvals by code in any 7 days (`_private_left`, counting
  `decided_by = 'private'`); after that the judge decides, appeal limits included. Its prompt still approves clothes or contact where others
  could see or feel it.
- `get_uncaged_spans(core, user_id, lo, hi)`: read-only, the stretches an exemption kept the lock open (opened until the relock, else until it
  ended), clipped to the range; health exemptions (`category = 'health'` or `decided_by = 'judge_health'`) and hygiene openings are left out.
  The daily evaluation scales the clean-day progress by it.
- `get_exemption_openings(core, since)` (D139): when the bot opened the lock for an exemption, for the keyholder-action watch.


## Already open counts as opened (live 2026-12-08, D151)

A health exemption approved while his hygiene opening was still open got HTTP 400 from Chaster and was recorded as never opened. The
opening (`chaster_execution/temporary_opening.py` `ExemptionOpening.open_for`) now reads Chaster's opening state first: when the lock is
already open, nothing is changed and it counts as opened (`detail` `already_open`, nothing to restore), and the relock is checked from then
on like any opening. A 4xx after the settings were written is checked the same way. An unreadable state never counts as open.

PE days (D110) are per wearer since D151: `schedule pe wed fri` (`schedule_settings/README.md`).

## An earned release of another wearer (D159, owner 2026-12-10)

The owner: he is let out "through using hygiene opening in chaster, not unlocking the whole lock of course - same as wear exemption". The release
engine decides as before (token, secret moment, vetoes, window, barrier limits); at the last step the executor calls `release_opener` instead of the
unfreeze, which is `ExemptionService.open_release`: a `wear_exemptions` row with the release's own id, `decided_by` `release`, 2 hours
(`RELEASE_HOURS`; 24 when their `release relock` switch is off, and then a late relock has no consequence). From there it is an exemption: the
combination appears in Chaster, the relock is read from Chaster, late is asked about, the opening's own settings go back. The owner's own release
is unchanged (an unfreeze).

- Nothing was sent or Chaster refused: the token goes back, it comes again by itself, and the owner is told.
- An unclear answer is never sent again. It is read: open now, or relocked since, means it opened; never open until its time is over means it did not,
  and the token goes back (`release_outcome`, `ReleaseEngine.mark_disproved`).
- While the lock is open already, or the last lock action is under 4 hours old, a due release waits and nothing is spent (`release_busy`).

For every opening: a lock that could not even be read is tried again on each pass (before, one unreachable moment ended an approved opening), and the
wearer is told when it opens. For another wearer `tell_owner` really tells the owner; "Your keyholder has been told" was said before and nobody was.

`let_out.py` understands another wearer's own words ("can you unlock me to clean?", "my wife wants me unlocked tonight"). It only offers a card, or the
list of ways (`system/wearer_ways_out.py`) when they ask without a reason. A plain "when can I get out?" stays a conversation.

**Found without the hygiene watch (D174).** The hygiene watch reads openings with the wearer's own Chaster connection, and a wearer who joined in the Chaster chat has none. So the
extension guard's pass reads their own weekend opening from the lock itself (`self_opening.own_opening`: open now, or the waiting time began after Saturday 00:00) and gives it to
`adopt_self_opening`, also when they opened and relocked while the PC was off.

## More time on a running exemption (D212, owner 2026-12-15)

"Don't do a button, just when I ask, it understands." While an exemption of theirs runs, a request for more time in plain words ("Can I extend
my exemption?", "I need another day", "12 more hours please"; `is_extension_request`, a request cue or "extend" is needed, so "I slept longer"
is not one) goes to `ExemptionService.ask_longer`. The time named (`extra_hours`) is kept; with no reason in the same message their next one
within 30 minutes is the reason (migration 130: `extend_hours`, `extend_asked_at`). The judge rules on it as on a renewal; a health need gets at
most 24 more hours from code when the judge can't decide; no time named means a day. Approved: `expires_at` moves and
`exemptions.exemption_extended` is written. Declined: it ends on time. Chaster is not touched: the lock is already open.
D213 (live, 2026-12-15): when the judge finds the reason unclear it asks its one question (migration 131: `extend_reason`, `extend_follow_up`),
and the answer is judged together with the first reason; only a second unclear answer ends it on time.
D216 (live, 2026-12-17): a request made while the exemption runs stays answerable for the whole 30-minute reply window, even when the
end passes meanwhile (asked seconds before the end, the follow-up question came after it and the answer was dropped).
D217 (live, 2026-12-17): past its end but not relocked, an exemption can still be extended; the more time counts from the old end (owner, 2026-12-17), never into the past, and the overdue
notice comes again at the new end.

## A reminder before the end (D214, owner 2026-12-15)

"Add it, but for hygiene I think 10 minutes before is better." One reminder while the lock is open: 10 minutes before a hygiene opening ends, 15
before an exemption or a release ("15 minutes left on your exemption: relock in Chaster by 21:30, then press I'm back."), with the I'm back
button. Its key carries the end, so more time (D212) warns again before the new end.


## Claude may shorten one (D225, owner 2026-12-17)

`ExemptionService.shorten_by_claude` (Claude's `exemption-shorten` command): a running non-health wear exemption ends earlier on his records. Never a
health one (category, its words or a health decision), never a hygiene break, at least 30 minutes from now, never longer than it was. He is
told the new end and why; event `exemptions.exemption_shortened`.

D226 (owner, 2026-12-17): `extend_by_claude` (Claude's `exemption-extend`) moves a running wear exemption's end later on his records, health
ones too, never a hygiene break, at most 3 days past its end at once, never because he asked. He is told the new end and why.


**D257 (owner, 2026-12-20): the photo check-in first.** With a photo check-in out and its picture not submitted yet, a non-health request gets `PHOTO_FIRST` and an "It's for my health" button instead of the category buttons (an exemption in force would skip the check-in). Submitted is enough; the vote doesn't have to be finished. `photo_waiting` reads Chaster again first, and unreadable pictures never hold a request up.
