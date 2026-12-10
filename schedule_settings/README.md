# schedule_settings: per-day end of the school/work day

Owner, 2026-11-25: "Per day end times, round it to 3 and 5 pm". His timetable has him home at 15:00 on Mon/Thu/Fri and at 17:00 on Tue/Wed;
one `WORKDAY_END` for every weekday took 1.5 free hours on three days and called him free on his way home on two.

- `schedule`: what is set. `schedule mon thu fri 15:00`: those days end then. `schedule tue wed default`: back to `WORKDAY_END`.
- Table `schedule_work_ends` (migration 095), written only by `service.py`; event `schedule_settings.work_end_changed`.
- `work_ends_for(db_path)` is one shared in-memory map per database, loaded once, updated by the command: a change applies at once, without
  a restart, everywhere a `WindowConfig` (`schedule_windows.windows.WindowConfig.end_of_work`) is used: free time, tasks, the release base.
- A time is refused when it isn't after the work start or leaves the evening too short before quiet hours (the release planner's room).
- Weekends and public holidays have no work time and cannot be set. Quiet hours and the work start stay in `.env`.
- Not built: school breaks (the owner was offered a `school off` command; not asked for yet).


## Weekend wake time (owner, 2026-11-28)

"On weekends I wake up usually at 10 am": Saturday and Sunday mornings stay quiet until his wake time (`schedule_quiet_ends`, migration 097,
seeded 10:00 for his bot; `quiet_ends_for(db_path)`, read by `WindowConfig.end_of_quiet`). His own setting is never overwritten by the seed.


## The week (D151, owner 2026-12-08: "Yes for both")

What was hard-coded for him is per wearer now, in table `schedule_week_days` (migration 118, event `schedule_settings.week_day_changed`):

- `schedule pe wed fri`: PE days, where a school exemption of a day or less is approved by code (D110, `ExemptionService.school_days`);
- `schedule no task tue`: days without the daily task (D136, `ObedienceTasks.task_free_weekdays`);
- `schedule optional mon thu`: days with an optional erotic task (D137, `ObedienceTasks.optional_weekdays`);
- `schedule pe none` clears one; `schedule pe` shows it. Saturday and Sunday can be named too.

`week_days_for(db_path, kind)` is one live set per database (`WeekDays`, behaving like the frozenset it replaced), updated in place, so a
change applies at once. His install seeds his days once (PE Wed/Fri, no task Tue, optional Mon/Thu); a day he switches off keeps its row
(`is_on` 0), so the seed never brings it back. Another wearer starts with none. While locked, adding a PE day or a task-free day makes the
week easier and waits 24 hours like a switch-off (`schedule:week:<kind>:<days>`); removing one, and any change to optional days (they only
add a task), applies at once.

## The hours a wearer is alone (D161, 2026-12-10; `alone.py`, migration 121)

Free time is not the same as being alone. `schedule alone weekdays 9:00-15:00`, `schedule alone today until 15:00`, `schedule alone none`, or the same
in ordinary words ("I'm home alone until 3"). A date wins over its weekday; `today none` means not alone today. On a day with such hours the daily
erotic task is planned only inside them (also during the work day, never in quiet hours); with none left that day there is no task and no
consequence. A workout may come in free time or in those hours. Another wearer only: the owner's tasks are planned as before.
