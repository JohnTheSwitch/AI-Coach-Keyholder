# health_data

Owner, 2026-12-01: Apple Health through the iPhone app **Health Auto Export** (REST API automation), over **Tailscale** only.

- `service.py`: stores a night's sleep (summarized per day) and workouts; nothing else from the export is kept. Only writer of
  `health_sleep` and `health_workouts` (migration 110).
- `receiver.py`: `POST /health` on this PC's Tailscale address, port 8790, bearer token from `data/health_token.txt` (made on first start).
  With no Tailscale address it does not start (the log says NOT active).
- Uses: a Watch-recorded strength workout (at least 30 min, average heart rate at least 85) passes the day's training session and takes the
  photo task off Chaster; after a night under 6 h asleep, the optional short session is not given. A workout typed into the Health app is
  never proof (its source is not the Watch).

## Phone setup

1. Install Tailscale on the PC and the iPhone, same account, both logged in.
2. `py -m cli health-token --owner-id <OWNER_USER_ID>` shows the URL and the header (a secret: for the owner's eyes).
3. In Health Auto Export: Automations, new **REST API** automation: that URL; Data Type **Health Metrics** with only **Sleep Analysis**,
   plus **Workouts**; Export Format **JSON**, Export Version **2**, **Summarize Data on**; HTTP header `Authorization` = `Bearer <token>`;
   Date Range: since the last sync (or the last 7 days); a sync every few hours.
