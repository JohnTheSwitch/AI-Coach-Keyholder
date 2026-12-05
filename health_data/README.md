# health_data

Owner, 2026-12-01: Apple Health through the iPhone app **Health Auto Export** (REST API automation), over **Tailscale**, or (owner,
2026-12-05, D109) with no Tailscale on this PC, over the **home network**: the export then arrives only while the phone is on the same Wi-Fi.

- `service.py`: stores a night's sleep (summarized per day) and workouts; nothing else from the export is kept. Only writer of
  `health_sleep` and `health_workouts` (migration 110).
- `receiver.py`: `POST /health` on this PC's Tailscale address, port 8790, bearer token from `data/health_token.txt` (made on first start).
  With no Tailscale address it binds to this PC's home-network IPv4 instead (192.168/16, 10/8, 172.16/12; never 0.0.0.0 or a public
  address); with neither it does not start (the log says NOT active). On the home network the token travels as plain HTTP.
- Uses: a Watch-recorded strength workout (at least 30 min, average heart rate at least 85) passes the day's training session and takes the
  photo task off Chaster; after a night under 6 h asleep, the optional short session is not given. A workout typed into the Health app is
  never proof (its source is not the Watch).

## Sleep Score (owner, 2026-12-02 / 2026-12-03)

- The sleep bonus scores a night like the Apple Watch (duration 50, bedtime 30, interruptions 20): High (85+) +0.08, OK (70+) +0.04 on an
  earning day. Apple's own score (`health_sleep.apple_score`, migration 112) wins when present.
- With the export running the screenshot is asked for only when the night has not arrived by 10:30 local (`screenshot_needed`, D109:
  the phone away from home); a screenshot is read any time and Apple's score from it still wins. Before the export runs: `sleep_photo.py`. Each morning the bot asks for the Sleep Score screenshot (queued, so quiet hours hold it); a
  picture in a DM is read by the local vision model (`system/sleep_photo_wiring.py`, qwen3-vl:8b-instruct). Code decides: only the page
  that shows a date, only today's date (the night that ended today), one score per night. Claude can also enter one with
  `sleep-score-record` (each use goes to Claude's review).

## Phone setup

1. Home network (D109): nothing to install. Keep the PC's address fixed (a DHCP reservation in the router), allow the bot's Python
   through Windows Firewall on port 8790 for Private networks, and allow Health Auto Export "Local Network" access on the iPhone.
   (Or Tailscale on the PC and the iPhone, same account: then it works away from home too.)
2. `py -m cli health-token --owner-id <OWNER_USER_ID>` shows the URL and the header (a secret: for the owner's eyes).
3. In Health Auto Export: Automations, new **REST API** automation: that URL; Data Type **Health Metrics** with only **Sleep Analysis**
   (a second automation, duplicated, for **Workouts**: one data type each); Export Format **JSON**, Export Version **2**, **Summarize Data
   off** (D111: each sleep stage separately, so a nap is never counted into the night; summarized days are still read); HTTP header `Authorization` = `Bearer <token>`;
   Date Range: since the last sync (or the last 7 days); a sync every few hours.

## Naps and stale questions (2026-12-05, D111)

- The first real export (summarized) counted a 17:14 nap into the next night: bedtime 17:14, its hours added. With Summarize Data off,
  stage entries are grouped into sessions (a gap over 90 min splits), and each morning keeps its longest session with at least 2 h asleep
  as the night. The oldest session of a post is left out when later ones exist (the date range may cut it; an earlier post brought it).
  Entries in an unknown shape are skipped and their field names (never values) logged.
- A screenshot question still waiting for quiet hours to end is withdrawn when the night's score or the export arrives first
  (`notifications.queue.withdraw_in_transaction`; live: the 09:14 screenshot, then the 00:05 question at 10:01).

## Paused export: the screenshot again (owner, 2026-12-05, D112)

"Let's pause this for the time being and just use the photo sending": the phone's uploads stopped reaching the PC. The export counts as
running only when it delivered within the last 6 hours (`export_running`, `HealthData.get_last_delivery_at`; a screenshot's own row is not a
delivery). Otherwise the morning question goes out as before, whether or not the receiver listens. A working export takes over by itself.

## The week's nights for the review (D115)

`get_sleep_nights(core, user_id, start, end)`: read-only, `{night_date, score, asleep_hours}` for each night with data, the score as
`get_sleep_score` gives it (Apple's own when he sent the screenshot). Used by the Sunday review's sleep line and chart.
