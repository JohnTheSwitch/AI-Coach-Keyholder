# silence

A wearer who stops writing (D312, owner 2026-12-28). After 2 days without a sign of them, nothing more is asked of them until they write.

- A sign: a message, a button, an answered check-in, a check-in's or task's photo. A day or more in which the bot itself was off isn't silence.
- Off: tasks, check-ins, spot checks, protocol duties, temptations, first messages and other routine notices. Findings wait, owed lines don't grow, and
  a day that lies entirely inside the silence is a paused day (no token, the streak stands still).
- The lock stays closed: no release opens while it runs, and no penalty, token or safety path changes. Emergency unlocks work as always.
- They get one kind message, the owner one line. Their next message or button ends it: open questions get their time back, and the first reply is kind.
- Additional wearers only, and never while they wear no lock.
- Owns `wearer_heard` and `silence_breaks` (migration 152). Events: `silence.started`, `silence.ended`.
