# milestones

D116 (owner, 2026-12-05: "On for me too"): a picture card when the wearer reaches a milestone.

## What is built

- **Days in the current lock:** 7, 14, 30, 60 and 100. Counted from when the bot first saw the lock (`release_engine`'s
  `get_lock_first_seen`), and only while a lock search finds the owner locked (`system/owner_lock.py`, `known_unlocked`). A new lock
  starts again from 0, so each lock has its own milestones.
- **Tasks done:** 10, 25 and 50 daily tasks that passed (verified, or credited by the owner): `get_tasks_done`.
- **Only the highest one not sent yet** goes out, so the first run or a long downtime never sends a pile of cards.
- **No table of its own.** The notification's dedupe key (`milestone:lock:<lock id>:<days>`, `milestone:tasks:<count>`) records what
  was sent. Event: `milestones.reached`.
- **The card** (`visuals/cards.py`, type `milestone`): the number, what it counts, and one line. Kind `milestone` is gold.
- **Switch:** `milestones off` / `milestones on` (`features/`). On unless the wearer switched it off.

Never shown: Trust, tokens, or anything about when the release comes.

## Deferred

- **Other wearers:** only the owner's bot runs the loop for now. Their lock age needs a per-tenant lock reader; their task count works
  already (`get_tasks_done` on their own database).
