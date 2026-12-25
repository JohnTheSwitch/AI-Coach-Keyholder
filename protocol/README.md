# protocol

**Question it answers:** which protocol rules does he follow now, did he follow them, and what fixed reply does a message get before the
model sees it?

Owner, 2026-11-15/16 (roadmap 6b, 6c, 6d, P2; autonomous queue A2, A3, A4).

- **Owns:** `protocol_ladder` (the step in force, since when, the next one once announced, when the year was finished) and `protocol_draws`
  (the monthly draw), migration 150.
- **The one-year program (D299, owner 2026-12-25):** 25 steps (`program.py` holds every word). A new step after `HOLD_DAYS` (14) good days with at
  most `MAX_MISSES` (1) missed check-in or program task, announced a day ahead; never a step back. Paused (vacation, halt, wear exemption, health
  break) = no climbing, and the good days count from the end of a health break. An exam step (8, 14, 20, 25) also needs its exam passed; one not
  passed comes again after two weeks.
- **Its tasks** are obedience tasks of their own (slot 4, keys `kneel:...`): the weekly evening, exams, toy care, and the Sunday inspection of a
  wearer without photo check-ins. This module plans and announces them; a miss becomes a missed check-in (`supervision.open_duty`, slot 95), never an
  obedience incident; "I have plans" moves one within the week for free. With photo check-ins on, the inspection is Sunday's photo check-in.
- **What fits** (`Can`, built in `system/protocol_wiring.py`): only gear the wearer owns and areas they love or like; a step that does not fit has
  other words, so the year stays a year.
- **Other wearers** are offered it once (locked, kinks known, kneeling no limit, no other question open) and start it with their yes. "stop the
  program" ends it at once, "start the program" goes on from the same step.
- **No debate (6b):** pushback on a rule (fixed English and Czech phrases) gets one fixed reply naming the open item (Penalty Window, lines
  owed, today's task) and "Arguing changes nothing." Nothing else that turn, no cost.
- **Wellbeing (6d):** the Sunday review asks how he really is; for 24 hours after it, a message with hard words gets a calm fixed check
  (health exemption, vacation), never a consequence.
- **How he is addressed:** a context fragment for the voice (`conversation_engine/context_providers/address_provider.py`): "slave"
  normally (boy / pet / toy / sub for variety), "good boy" only after a verified task in the last 24 hours, no title and no praise during a
  Penalty Window; when the window ends, one DM: "Window's over. Good boy for getting through it."
- Health, safety and emergency words always pass the gate untouched.

## Respect toward the keyholder (D186)

Owner, 2026-12-11/12, after calling his keyholder a name: "I don't like that I could speak to my mistress like that", then "Yes, I want you to add this rule".
His rule only (wired in `bot/discord_bot.py`); `respect.py` owns `respect_incidents` (migration 126).

- A clear insult aimed at the keyholder (`conversation_engine/insults.py`) gets "Nobody speaks to me like that. Apologise, in your own words. Until you do, I
  don't talk with you." Until he apologises, every message that would reach the conversation gets only "Apologise first."
- Another insult within 7 days of the last one: the same, and 20 lines, "I speak to my Mistress with respect." (`respect.repeated`, consumed by `lines`).
- Insults within 10 minutes of the one that opened an incident are the same outburst.
- An apology ends it; the model accepts it briefly.
- It sits right before the conversation, so everything earlier works as always: commands, buttons, the stop word, task reports, check-ins (recorded
  before it), explanations, exemptions, lines. Health, safety and a hard moment always reach the conversation and never count (philosophy 2.19, 3.9).
