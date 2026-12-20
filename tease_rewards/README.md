# tease_rewards

Tease sessions earned by workouts (D252, owner 2026-12-20, idea 4 as a trial he can switch off; step 4 of the approved order).

- A training session verified in Chaster (obedience `get_training_outcomes`, looked at every 5 minutes for the last 2 days) earns one
  Deep Diver tease session: 20 minutes for a full session, 10 for a short one. A DM with "Start it" (scope `tease`, kind `tease_reward`).
- He starts it within 48 hours with the button, when he is alone with the toy in. The bot plays the `tease` profile at his own level;
  Pause / Continue / Stop. One use each. If the toy can't be reached, the reward stays his.
- Never while `blocked(now)` (a day without toy sessions from a punishment, step 5). `tease rewards off` switches it off (features; while
  locked, a switch-off waits 24 hours like every other).
- `tease_rewards` (migration 140). Events: `tease_rewards.earned`, `.started`, `.ended`, `.expired`. A session left running by a restart
  counts as played. His install only (the toy is the owner's).
- 30 days to 19 Dec would have earned 3 sessions (60 minutes): the reward isn't the bottleneck, verified workouts are.
