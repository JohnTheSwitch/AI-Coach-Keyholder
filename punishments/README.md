# punishments

Punishments the keyholder chooses (D253, owner 2026-12-20, idea 1 as a trial he can switch off; step 5 of the approved order).

- **A Warning:** the bot chooses 20 lines (as before), 10 minutes kneeling or 10 minutes corner time, never the same kind as the previous
  Warning. Lines calls `choose_for_warning_in_transaction` inside its own consumer, so lines are only assigned when the choice is lines.
  A posture comes as an obedience task (slot 6, `punishment:kneel` / `punishment:corner`, one a day): in free time, a phone timer, a
  Chaster photo at the end from behind or below the neck. Missed, it is a missed task like any other. A withdrawn incident's posture is
  never planned.
- **A penalty window:** its 40 lines stay, plus one day without toy sessions (the next free day, never more than 3 in a row). On that
  day tease rewards can't start; the plug for lines still can (it is a punishment itself).
- Kneeling and corner time only for Warnings: a photo shows the position, not how long it was held.
- `chosen punishments off` (features; while locked a switch-off waits 24 hours): new incidents get plain lines again. Already chosen ones stay.
- Tables `punishment_choices`, `toy_free_days` (migration 141). Events `punishments.chosen`, `punishments.toy_free_day` (both shown in
  the incident's effect line). His install only.
- 30-day replay: 140 lines plus 50 minutes kneeling and 10 minutes corner time instead of 260 lines.
