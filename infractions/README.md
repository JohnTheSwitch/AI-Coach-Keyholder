# infractions

The automated detectors (migrations 047, 050) and the one path every finding takes to an Incident. On by default: `ENABLE_HYGIENE_WATCH`, `ENABLE_LOCK_CLAIM_WATCH`
(each needs its Trust domain to exist, or it reports NOT active).

## The wearer is asked, the system judges (owner, 2026-11-10)

There is no second person to press a keyholder button: the Keyholder is the system's own role (philosophy 2.9). So a finding is a question first:

1. **Asked.** The wearer gets what was found, with **Explain** and **It was a health or safety need**, and twelve hours to answer.
2. **Health and safety, by code.** The health button, or an answer that mentions a health need, pain, an injury or an emergency, clears it without any
   model (3.9, 3.10). An Emergency Override, an approved exemption or a vacation overlapping the finding clears it at every step. A missed task is the exception for an exemption: it clears it only when it was still running in the task's last hour, or the last two hours of a full workout (D195).
3. **Judged by the model** (`judge.py`), against the detector's facts, not on trust: `explained` clears it; `unclear` gets one follow-up question, and
   still unclear clears it (2.12); `not_explained` decides it. An apology or admission is not a reason (live, 2026-11-10, the model took one for one):
   it decides it too, and `admitted` makes the confirmed Incident self-disclosed, which softens its Trust effect. "Already explained" is judged on
   the wearer's recent answers to the same kind of finding.
4. **Silence.** An unanswered hygiene finding never counts (it may be the health need Mandatory Access exists for). Anything else unanswered is decided,
   filed under `DETECTION_UNANSWERED`, which is warning-only: Trust and a Warning, never a Penalty Window.
5. **Appeal.** A decided finding counts after two hours. In that time the wearer may appeal once (owner, 2026-11-13: one appeal for any judge, and it must bring something new). An appeal with no new word beyond the earlier answers (filler like "really", "sorry" aside) is rejected in code without asking the model again (`brings_nothing_new`); otherwise it is judged, and the model also says whether it brought new information. An accepted appeal clears it, a rejected one counts at once.
6. **Counted.** The system registers the Incident and confirms it itself (`ConfirmationSource.SYSTEM_VERIFIED`). The Penalty Engine decides what follows.

A model that is down or answers nonsense is never a verdict: the answer waits as `judging` and is retried; after three days it is dropped. The wearer's
own words are kept for the audit and erased by `forget all`. Rejected community photos (`peer_review`, through the bot's wiring) and the check-in
escalation's Incident (adopted from `incidents`) take the same path.

Every question, verdict (with its reason and whether code or the model decided), clearing and confirmation is written to `logs/decisions.log`
(`infrastructure/decision_log.py`). After the PC slept, the detector loop moves open deadlines by the time it was asleep (`SLEEP_GAP`, 10 minutes
over the interval).

## Files

- **`signals.py`**: the path above.
- **`judge.py`**: health and safety in code, then the model's strictly parsed verdict. The explanation is fenced as data.
- **`excuses.py`**: Emergency Override, exemption, vacation. A failed read excuses too.
- **`hygiene.py`**: `HYGIENE_MISUSE`, from Chaster's `temporary-opening` state and the wearer's own answer.
- **`lock_claims.py`**: `EPISTEMIC_MISREPRESENTATION`, from `lock_reports` and `unlockedAt`.
- **`health_claims.py`**: G5, `FALSE_HEALTH_CLAIM` (see below); also the only writer of `emergency_unlocks` (migration 076).
- **`wiring.py`**: the configuration and the loop.

## What it never does

- It never touches a token, a window or a lock, and imports nothing that could (guard test). It reads Chaster, writes local records and queues notices;
  the Trust Manager is reached only through the two callables the wiring passes in.
- Mandatory Health Access and the Emergency Override are never delayed, refused or made conditional, and never depend on a model. A genuine
  need never reaches an Incident; only a claim reviewed afterwards and confirmed false does (G5, philosophy v1.17).
- Frequency alone is never a basis for scrutiny (philosophy 3.9): it is counted and asked about (`system/health_pattern.py`), never evidence.
- Limits derived from Trust are shown to the judge only, never to the wearer.
- It never creates a Trust domain, and a hygiene finding is never filed under another domain (3.7).

## The conversation model knows the questions (owner, 2026-11-12)

Live, "What about my incident?" ten minutes after a finding was counted got "No report from you yet". `get_recent_questions()` hands the open ones
and those of the last 7 days (wording, stage, local deadline; never a score) to
`conversation_engine/context_providers/detector_questions_provider.py`, rendered as authoritative state. Nothing said in the chat counts as the
answer; the user still answers under the system's message.

## Owning up (owner, 2026-11-12, option A; migration 052)

Live, the wearer wrote that they had edged during a hygiene opening, and no rule saw it. Now `self_report.is_hygiene_confession` (deterministic, English
and Czech, deliberately broad) puts a card under the bot's reply: "Did you just tell me you used a hygiene opening for something other than hygiene?".
`InfractionSignals.offer_self_report` stores it as `offered` (kind `self_report_hygiene`, the wearer's words in `explanation`, erased by `forget all`).
D242 (live, 2026-12-19): the act has to be told in a sentence that is neither a question ("Do I have permission to ...?", "Could you tell me
whether ...") nor a denial ("No, I didn't ...", "I won't ..."); a question about permission and repeated "No" answers each got the card before.

- **Yes, I did** -> `decided`, verdict `self_reported`, `admitted` = 1, rule group HYGIENE_MISUSE; after the appeal window it is confirmed with
  `self_disclosed` cooperation, so it weighs less than a detected one. One appeal is possible, as everywhere.
- **No, you misread me** -> cleared, nothing recorded. An unanswered card lapses after 12 hours, also without a trace.
- An approved hygiene opening never excuses it (it happened during one by definition).
- One open card at a time. The model sees the card as `awaiting_confirmation` in its detector-question context.

## The reply to a confession (2026-11-12)

Live, the model answered a confession with "Good for you, taking care of your hygiene needs", and an earlier turn saved it to memory inverted
("without edging"). `ApplicationService.confession_check` (the same `is_hygiene_confession`) now runs before the model: such a turn gets
`CONFESSION_NOTE` as its last system message (never praise, name what they did, not pleased, telling was right, no mention of the card), is a plain
context turn (no coach proposal, nothing saved to memory) and is remembered as conversation. The card under the reply is still what records it.

## Judges are deterministic (owner, 2026-11-13)

Every judge call (`judge_complete` in the bot) runs at temperature 0 with a fixed seed (`ModelGenerationRequest.deterministic`), so the same
explanation always gets the same answer: an appeal cannot win by being asked again.

## Taken anyway (owner, 2026-11-13; migration 055)

`record_override_in_transaction` files kind `exemption_override` (rule group `EXEMPTION_OVERRIDE`, warning only) in the exemption's own
transaction: decided at once as self-reported and admitted, confirmed on the next pass with self-disclosed cooperation, never excused.

## Health and emergency claims reviewed afterwards (G5, owner 2026-11-15; migration 076)

A health opening, a health exemption or a Chaster emergency unlock is granted at once, as always. Afterwards (`health_claims.py`) it is reviewed
when a stored fact puts it in doubt, and only then (a Chaster emergency unlock: always, since 2026-11-16):

- it lasted longer than **3 hours** (the owner's limit: always reviewed, with or without anything else), counted to Chaster's relock or, for an
  emergency unlock, to the first pass that sees a lock locked again; still open after 24 hours is reviewed without waiting. Except (D235, owner
  2026-12-18): a health exemption whose extra time the judge already approved on a stated reason, or Claude extended (`extension_vetted_at`),
  is not reviewed for its length while it ends within that approved time;
- a request for a break or an exemption was **declined within 12 hours before** it (a request declined because the model failed does not count).

The question names which claim and when ("from 15 Dec 06:49 to 17 Dec 15:19", in the wearer's time), and so does the notice when
it goes unanswered (every unanswered notice now starts with the finding's detail). The review is a `health_claim` question on the path above, with three differences: no health button and no health shortcut (the claim is the
health need, so `judge.py` gets its claim instructions: a genuine need is the default, length alone is never proof, only an explanation that shows
it was not a health or safety need, or gives none, is `not_explained`); nothing excuses it (its own opening would); and a confirmed one is
`FALSE_HEALTH_CLAIM`, a full Incident in the Honesty domain (catalogue severity SEVERE, not warning-only). Still unclear after one follow-up
clears it (2.12); silence is the usual `DETECTION_UNANSWERED` warning, except for a Chaster emergency unlock (owner, 2026-11-16:
"every emergency unlock is asked about; unexplained = a serious incident"): every one is asked about, and silence counts as `FALSE_HEALTH_CLAIM`
(the appeal stays, for when the emergency itself kept him from answering). One review per claim. An emergency unlock first seen more than 48 hours
after it happened (an old lock on the first run) is never reviewed. Needs the `honesty` Trust domain (`HONESTY_TRUST_DOMAIN`).

**Bug fixed with it:** `proof_failed`, `contradiction`, `relock_picture_missing` and `obedience_missed` were never in the table's kind CHECK, and
`INSERT OR IGNORE` dropped them silently. Migration 076 widens it; `tests/infractions/test_health_claims.py` stores every `SignalKind`.

## A release he never opened (bug fix 2026-11-17)

A release-window overrun asks for the relock picture. When he answered "I was never unlocked", the model read it against "release confirmed"
and said not explained. Now code decides it first: `stayed_locked(window_start, window_end)` (`system/keyholder_lock_source.get_lock_stayed_locked`,
from the lock observations) returning True clears the finding as `never_opened`, both before the judge and again before it counts. False, unknown
or an unreadable observation changes nothing.

## The lock history (owner, 2026-11-24)

"The system could check chaster logs and try to find hygiene openings that weren't allowed." Every 30 minutes the hygiene watch also reads
the lock history (`POST /locks/{id}/history`, read-only, the newest 100 entries). A `temporary_opening_opened` from the last 3 days that the
watch never saw (the PC was off or asleep) and the bot did not open itself (no `wear_exemptions` opening within 5 minutes) is recorded with
the history's times (a relock entry, `temporary_opening_locked` or `..._late`, gives a known length) and asked about: "Ask, then judge", the
same planned-or-health question and the same judging as a live one. A relock found late afterwards goes the usual late way, the same as live
(`chaster_execution/temporary_opening.py` now matches every relock type, the late one included). Last night's opening (2026-11-23 22:28) was
left as it is, by the owner's choice.

**Excused before judging (live, 2026-11-25).** When he answers, `_judge_now` first asks `Excuses.reason` for the finding's window (an approved
exemption, a vacation, an emergency): an excused window is closed by code ("covered"), before any model. Before, the excuse was looked at only
by the deadline and before counting, so an answer could wait on a model that was down.

## Coming while locked (owner, 2026-11-29: "Token and incident"; migration 103)

Live: "I just made myself cum in the cage." got small talk and nothing else. Now `is_caged_orgasm_confession` (first person, done, never a
question) puts a card under the reply while he is locked (not during a hygiene or partner opening, or with no lock:
`system/self_report_wiring.py`). Only his "Yes, I did" decides: a `caged_orgasm` signal, self-disclosed, rule group `CAGED_ORGASM` (MINOR,
not warning-only: a second within 30 days can open a Penalty Window; lines "I do not cum without my keyholder's permission."). When its
incident is confirmed, `release_engine/caged.py` charges 1 token in that event's transaction, whatever the balance; a withdrawal gives it
back. His message of 29 Nov 22:41 got the card once (`offer_tonight_once`).

D196 (owner, 2026-12-13, yes): an exemption is for wearing, so coming while the cage is off for one (also once its time is over and before he
relocks) counts the same; the card says so (`EXEMPTION_ORGASM_QUESTION`). A hygiene or partner opening and a release are unchanged
(`opening_allows_coming`). The model gets `CAGED_CONFESSION_NOTE` only when coming counts at that moment, and each of several quick messages is
read on its own. A card may carry a fixed cost (`token_cost`, migration 128): Claude's `caged-offer` offers one for an earlier message, with the
cost the owner agreed to.
D242 (live, 2026-12-19): an earned release and a partner opening are stored as exemptions; `in_force_kind` and the model's lock facts now name
them `release`, so coming during one gets no exemption card and the model is no longer told it counts.
D197 (owner, 2026-12-13): of a two-token slip (during a Penalty Window) one token comes back after 7 clean, earning days without another
slip (`release_engine/caged.earn_back_in_transaction`, asked by the daily evaluation).

## Claude's review (owner, 2026-11-30)

Some findings are reviewed by Claude, never by the wearer or the local model (`claude_review`, migration 106; the owner CLI `tamper-review`
lists and decides them): tamper findings (48 h, then SYSTEM_TAMPERING), owner commands that cleared a consequence (raised as tamper findings),
a health button pressed after he owned up or lost (`late_health`: cleared at once and counted in G2; Claude may count it as a false health
claim; unreviewed it stays cleared), and an answer the model could not judge for JUDGE_GIVE_UP (`unjudged`: unreviewed in 48 h = unexplained).
Owner, 2026-12-06 (D131, too many DMs; chose "Claude's review notices"): a tamper finding sends no DM when raised, confirmed or cleared by
Claude (it was never his to explain, and most are Claude's own work); he hears of one only when it counts (rejected, or not confirmed in
48 h), and that DM starts with what it was.
The judge gets the bot's own records for the window (`system.keyholder_lock_source.describe_records`): a claimed outage they do not show is
not an explanation.


## Self-unfreezes (D122, owner 2026-12-05: "An unfreeze the bot didn't do is treated as tampering"; migration 113)

Single-account mode only. The wearer's lock lets him freeze and unfreeze, so `self_unfreeze.py` reads the lock's Chaster history and raises
one SELF_UNFREEZE signal (rule group SYSTEM_TAMPERING, minor evidence) per `lock_unfrozen` entry that came after the bot's own freeze, with no
unfreeze by the bot within 5 minutes and not marked as a keyholder's, an extension's or the system's. He is asked first, like every detector
finding; health or safety clears it, an approved exemption or vacation excuses it.


## Self-made extension changes (D123, owner 2026-12-05: "Finding + put back"; migration 114)

Single-account mode only. His self-lock lets the wearer edit extensions (the bot needs that to set them), so `self_extension_edit.py` reads
the lock's Chaster history and raises one SELF_EXTENSION_EDIT signal (SYSTEM_TAMPERING, minor evidence) per `extension_enabled`,
`extension_updated` or `extension_disabled` entry after the bot first saw the lock that no edit of the bot's explains (the bot journals each
edit before sending it; an entry from 5 minutes after one down to 1 minute before it is the bot's). A change he made just before the extension
guard put it back still counts. The guard restores what the coach enforces.

Also (2026-12-05): the self-unfreeze watch reads the bot's own freezes a year back (was 14 days), so a lock frozen for weeks stays the bot's.


## Keyholder actions (D139, owner 2026-12-07: "It's a way to do something unauthorized to my lock"; chose "Detect + hide window"; migration 115)

Two-account mode. The keyholder account stays signed in to chaster.app on his PC (D120), and he knows its login, so `keyholder_action.py`
reads his lock's Chaster history and raises one KEYHOLDER_ACTION signal (SYSTEM_TAMPERING, minor evidence) per entry marked as the
keyholder's from 2026-12-07 14:00 UTC on (and after the bot first saw the lock) that the bot's own work does not explain: an unfreeze with no
freeze/unfreeze call of the bot's within 5 minutes, a time change with no timer-to-0 call within 5 minutes, an opening with no exemption
opening (1 minute before to 5 minutes after), an extension change with no journaled edit, and any unlock, deletion, archive, resignation,
conversion to a self-lock, trust, deserted-combination policy, limit, settings, timer or combination entry (the bot never does those). A lock
that drops out of the owner's lock search (unlocked or given up as the keyholder) gets its history read once more while the bot runs. Assigned tasks, pictures and freezes are not watched. He is asked first, like every
detector finding; health or safety clears it, an approved exemption or vacation excuses it.

One act, one finding (D144, owner 2026-12-08: "I approve: Two incidents for one act"; live, 07:21-07:22: an extension changed,
then an opening, 8 seconds apart, raised two findings): entries less than `ONE_ACT` (15 min) after the previous one are grouped
(`group_acts`) into one finding named after the first entry, whose question and facts list them all.

## The health button asks first; health on the lock is reviewed (D145-D146, owner 2026-12-08: "Yes, I want the changes")

Live, 8 Dec: meant for this morning's two keyholder findings, his second health press landed on the day before's missed-workout card,
and the opening itself was cleared by health although he had said it was for a sport event.

- D146: "It was a health or safety need" now asks "A health or safety need for this one: <finding> (raised <date>)?" with **Yes, health
  or safety** (`infraction:hyes`, which clears it as before) and **No, not this one** (`infraction:hno`, nothing changes).
- D145: health on a finding in the SYSTEM_TAMPERING group (keyholder action, self-unfreeze, self-edit) still clears it at once, and
  also goes to Claude's `late_health` review, like a late press: confirmed unless the facts contradict a health need.

## `findings`, and a pressed card keeps the others' buttons (D147, live 2026-12-08)

The dispatcher sends cards that are due together as one message; pressing a button removed every button on it, so the extension-change
card lost its Explain when he answered the opening card. Now only the pressed card's buttons go (`remaining_actions`), "No, not this
one" gives the card's buttons back, and `findings` in the DM lists his open findings (not Claude's reviews) with their buttons again
(`InfractionSignals.open_cards`).

**A reason without the button (D174).** Another wearer who writes why something didn't happen while a question is open is asked whether that is their answer (`get_open_question`,
`system/wearer_everyday.py`). Only a yes hands it in; "It was a health or safety need" stays one of the answers.

**"What incident?" (D175).** Answered from the confirmed findings of the last 7 days (`recent_incidents`; the question is recognised by `asks_which_incident` in `application/natural_queries.py`),
each with its day and the reason that was given. An open question is not listed there; `findings` shows those.
