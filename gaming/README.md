# gaming

Gaming mode (D248, owner 2026-12-20): while he plays, the bot doesn't load the conversation model, so the graphics card is free.

- `gaming` in the DM turns it on for 2 hours; `gaming off` (or the button) ends it.
- At 1 h 45 the bot asks "Still playing?". `yes` / "still playing" (or the button) gives another 2 hours from then; no answer ends it at 2 hours.
- A restart always ends it, with a notice.
- While it runs no request reaches Ollama (`conversation_engine.ollama_adapter.set_model_paused`), for him and for other wearers in the
  same process. Model replies wait in the answer-later queue (D205) and are answered once it ends. Everything decided in code (deadlines,
  relocks, lines, status, buttons) keeps working. Screenshot readers (Sleep Score, Duolingo) say they couldn't read the picture.
- Owns `gaming_sessions` (migration 136). Events: `gaming.started`, `gaming.extended`, `gaming.ended`.
