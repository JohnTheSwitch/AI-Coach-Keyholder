# health_data

Sleep, one night per morning, from the Sleep Score screenshot he sends in a DM.

## D141: the Apple Health export is removed (owner, 2026-12-07)

"Removing tailscale is yes" (the roadmap's 3.3: install Tailscale for automatic sleep data, or remove the Health endpoint). The export
had been paused since D112 (the phone's uploads stopped reaching the PC), so the screenshot was already the only working source. Removed:
`receiver.py` (`POST /health` on port 8790, Tailscale or home-network address, bearer token), `HealthData.ingest` and the sleep-stage
parsing (D111), the Watch-workout proof for a training session (no workout ever arrived), the export checks of the morning question
(`export_running`, `screenshot_needed`, D109/D112) and the `health-token` CLI command. Kept: migrations 110 and 112 (`health_workouts`
stays empty and unread), the export's eight nights of 1-5 Dec (still scored by `sleep_score`, since Apple's own score was not sent).
`data/health_token.txt` is no longer read. The history of the removed parts is in git (D90, D109, D111, D112 in `docs/roadmap.md`).

- `service.py`: only writer of `health_sleep`. `HealthData.record_apple_score` (the screenshot, or Claude's `sleep-score-record`),
  `get_sleep_hours`, `short_night` (under 6 h asleep: the optional short training session is not given); `get_sleep_score`,
  `get_sleep_nights` (read-only, for the sleep bonus and the Sunday review).
- `sleep_photo.py`: the morning question and the screenshot reader.

## Sleep Score (owner, 2026-12-02 / 2026-12-03)

- The sleep bonus scores a night like the Apple Watch (duration 50, bedtime 30, interruptions 20): High (85+) +0.08, OK (70+) +0.04 on an
  earning day. Apple's own score (`health_sleep.apple_score`, migration 112) wins when present.
- Each morning the bot asks for the Sleep Score screenshot (queued, so quiet hours hold it); a picture in a DM is read by the local vision
  model (`system/sleep_photo_wiring.py`, qwen3-vl:8b-instruct). Code decides: only the page that shows a date, only today's date (the
  night that ended today), one score per night. Claude can also enter one with `sleep-score-record` (each use goes to Claude's review).
- A question still waiting for quiet hours to end is withdrawn when the night's score arrives first
  (`notifications.queue.withdraw_in_transaction`; live: the 09:14 screenshot, then the 00:05 question at 10:01).
- Never in the evening (live, 2026-12-08: asked at 05:27, the PC went off, "Good morning ..." went out at 20:25): from 12:00 local
  (`ASK_UNTIL`) the question is not asked, and one still waiting from that morning or an earlier day is taken back, also at start-up
  before anything is sent (`SleepPhoto.withdraw_stale`).

## The week's nights for the review (D115)

`get_sleep_nights(core, user_id, start, end)`: read-only, `{night_date, score, asleep_hours}` for each night with data, the score as
`get_sleep_score` gives it (Apple's own when he sent the screenshot). Used by the Sunday review's sleep line and chart.
