# effects

The effects record (D249, owner 2026-12-20, policy 2: "what would push me most to workout more or behave better is seeing directly how my
decisions effect things"). Step 1 of the approved build order (effects record + effect lines -> evening summary -> milestones -> tease
rewards -> chosen punishments -> ratchet -> training-only mode).

- Every consequence other modules already decided is stored with its cause in `effect_lines` (migration 137): a confirmed incident and
  its warning, lines, penalty window and Trust fall; a day's evaluation with a release token and the clean streak; lines grown; a set done
  and what's still owed; a Trust area rising for a reason (relocked on time, task done, honest about a task, an honest week, owned up,
  incident withdrawn). Check-in Trust moves are left out (small and every few hours).
- One DM per cause once its effects have settled (2 minutes): `**Orgasm while caged confirmed** -> Warning . +20 lines . Routine Trust
  falling`. Kind `effects` ("What it led to").
- Trust only as a direction, never a number; token changes named unasked (owner's "yes to all 4", 2026-12-20). Never the release hour.
- Small effect lines (a Trust area rising for a reason, kind `effects_small`) wait for the evening summary (D250).
- Read API `get_effects_between(core, user_id, start, end)` for the evening summary and the weekly chart (next steps).
- Owner only: other wearers didn't approve Trust directions or token lines.
- 30-day replay before going live (20 Nov - 19 Dec): 64 lines, about 2 a day.

Not yet: "before you choose" previews on buttons (they come with milestones and rewards, which have something to preview).
