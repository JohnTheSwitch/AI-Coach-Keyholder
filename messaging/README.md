# messaging

Channel-neutral messaging layer (v0.39 dual-role, Phase B). See `docs/architecture/dual_role_and_messaging_proposal.md`.

- `models.py`: `ChannelType` (`discord`, `chaster`) and `UnifiedMessage(user_id, channel_type, content, raw_payload, reply())`. `reply()` answers on the
  channel the message came from; `raw_payload` (ids only) is kept out of `repr`/equality; content is capped at 4000 characters.
- `adapter.py`: `BaseMessagingAdapter` (`send_message(target_id, content) -> bool`, `handle_incoming_message(payload)`). `send_message` never raises.
- `discord_adapter.py`: `DiscordMessagingAdapter` wraps the Discord client: DM delivery (split at 2000 characters), `unify(discord.Message, user_id)`, and
  `handle_incoming_message` that calls an injected handler and replies with its answer (a failing handler gets a fixed neutral text).
- `routes.py` + migration 032 (`message_routes`): per-user default channel and optional per-Chaster-lock override; no row means Discord; a `chaster` route
  must carry the conversation id (`POST /conversations/{id}`). Domain-service writes only; nothing here is reachable from a model.
- `send_dm` (`discord_adapter.py`) is the only code that opens a DM. Proactive notices reach it through `notifications/`, check-in prompts directly (`bot/checkin_sender.py`).
- `router.py`: `MessageRouter.send_to_user(user_id, text, chaster_lock_id=None)` picks the adapter from the stored route; a preference whose adapter is not
  registered is NOT silently redirected (opt in with `fallback_to_discord`); `send_blocking(...)` bridges worker threads (the periodic cycle).

Phase C (below) added the Chaster channel. Still not done: moving the bot's `on_message` and the
check-in sender onto the adapter (the check-in port needs the delivered / undeliverable / unknown distinction, which a boolean cannot carry).
`bot.messaging_router` is built in `main()` with the Discord adapter only.

## Phase C: the Chaster chat channel (migration 033, `ENABLE_CHASTER_MESSAGING`, default on; each user still opts in)

- `chaster/conversation_client.py`: `POST /conversations/{id}` (send), `GET /conversations/{id}/messages` (poll), `GET /conversations/by-user/{userId}`
  (find); scope `messaging`.
- `chaster_adapter.py`: `ChasterMessagingAdapter` (outbound via the bot account's token, chunks of 1500 characters, best effort; inbound through an injected
  handler, answered on the same conversation).
- `chaster_poller.py` + `chaster_loop.py`: Chaster has no webhooks, so conversations of OPTED-IN users are polled every `CHASTER_CHAT_POLL_SECONDS` (min 15).
  The first poll only arms (no history replay); only plain `message` entries sent by the user's own Chaster account after arming and not older than a day are
  handed on (the bot's own messages, other participants and system logs are ignored); at most 3 per poll; ids are recorded as seen BEFORE hand-over
  (at-most-once). The provider's page order is not assumed.
- `by_hand.py` (D306): the bot and the owner write from the same keyholder account. A digest of every message the bot sends is kept, so one without a
  digest was written by hand; its time goes to `chaster_by_hand` in the owner's database, never its text.
- `channel_service.py` + the `channel status|discord|chaster` commands: the per-user opt-in. `channel chaster` needs the flag, the user's Chaster
  connection, a bot connection with the `messaging` scope and an EXISTING Chaster conversation with the bot account (the user messages it first).
  Switching back is `channel discord`, only from Discord.
- **Untrusted text:** inbound Chaster messages enter `ApplicationService.handle_conversation_only` - conversation input only. Never a command, an onboarding
  answer, a check-in reply or an approval; plain text replies; no reply for a user who has not finished onboarding.
- **Secrecy:** the reply is produced by the same conversation engine (same guardrails, same coarse release enum, no timestamps). The `messaging` package imports
  no release/rules/penalty/trust module (AST-guarded).
- With the flag off, or when Chaster delivery fails, the production router falls back to Discord. Check-in prompts still go to Discord only.


## Keyholder inbox watch (owner, 2026-11-13)

Nobody reads the keyholder account. `keyholder_inbox.py` lists its Chaster conversations every 5 minutes (`GET /conversations`, statuses
`pending` and `approved`, scope `messaging`, read-only; `ChasterConversationClient.list_conversations`) and forwards each new last message from
anyone but the owner (`OWNER_CHASTER_ACCOUNT_ID`) and the account itself to the owner's DM through the notification queue, once. Forward only
(the owner's choice): nothing is ever sent from the account. The first successful pass is the baseline. State: `keyholder_inbox_seen`
(migration 059), conversation id and last message id only. Active when Chaster chat is ready and OWNER_USER_ID is set.

**An invited person (D156, 2026-12-10).** The watch reads only each conversation's newest message, so `accept` followed by a second message within
the same minute, or by one written from the keyholder account, was lost without a trace. For an invited person the conversation's messages are read
(`GET /conversations/{id}/messages`): their newest `accept` or `decline` written after the invitation counts. Read when the conversation changed and
once after every start; a failed read is tried again on the next pass. `invitation_answer` is the one place that says what counts as an answer.

## The Chaster channel in full (owner, 2026-11-28)

Approved "1,2,3 - yes": a message from the wearer's own Chaster account may do everything a Discord DM can. For a user whose route is
`chaster`, the poll hands each message to `bot/discord_bot._chaster_turn`: a typed answer (`TypedActions.match`: the number or the option's
words, newest message's options only, 24 hours) is pressed through `ActionDispatcher` exactly like the Discord button, as that user;
anything else goes to `ApplicationService.handle_message_as` (onboarding, commands, check-in replies, conversation). Replies, notices
(`notifications/delivery.py`) and check-in prompts (`bot/checkin_sender.chaster_send`) go to Chaster, buttons as numbered options.
`handle_conversation_only` remains for callers that only chat.

## Pictures and whole replies in Chaster chat (D117, owner 2026-12-05)

"If it needs to send chart and chaster doesn't support that, let it send as a picture": Chaster chat takes image attachments (API 0.35.0:
`POST /files/upload`, multipart `files[]` and `type=messaging`, returns a token that the send body carries as `attachments`;
`ChasterConversationClient.upload_pictures`, our own cap 8 MB). Every drawn card (`visuals.cards.render`) therefore goes there as a picture:

- **Notices** (`NotificationDelivery(picture_for=...)`): the notice's own card (the Sunday review's charts, milestones), or the card of its
  kind (`style_for`, e.g. a task card), exactly as on Discord; an embed's fields become text lines.
- **Replies** (`messaging/chaster_reply.py`, used by `bot/discord_bot._chaster_turn` and the tenant chat turn): the reply and its follow-ups
  are one Chaster message, their buttons one numbered list (`TypedActions.offer` keeps only the newest options, so they must not be offered
  one by one), their cards attached (at most 4).
- **The adapter** uploads once and attaches the pictures to the first chunk of a long text; a failed upload, or a client without uploads,
  sends the text alone. `MessageRouter.send_to_user(pictures=...)` passes pictures to Chaster only (Discord draws its own cards).

Not built: pictures the wearer sends in Chaster chat are not read (on Discord only the owner's Sleep Score screenshot uses them).

## One list failing (D134, live 2026-12-06)

From 10:49 Chaster answered 403 to the keyholder account's `GET /conversations` and every pass stopped, with only the error type in the log.
Each list (`pending`, `approved`) is now read on its own: one that fails is named in the warning (type and HTTP status) and the other is still
forwarded. Both failing still fails the pass, and the first pass ever is the baseline only when both lists were read.

D138 (the same day): both lists kept failing with 403 while the Chaster app showed the account's messages as usual; the token still
holds `messaging:read` and the public spec is unchanged. A refusal now carries Chaster's own reason, or says it was an HTML page from a
proxy (`chaster/conversation_client.py::_why`).

## Sent while the PC was off, over Chaster (D171)

`system/tenant_loops.py` reads a wearer's chat before each cycle, so nothing is judged as missed while its answer waits there; right after a start the first cycle waits up to
`START_TRIES` rounds for a chat that can't be read yet. `messaging/late.py`: a message older than 5 minutes is handled at the time it was sent (as on Discord since 2026-11-10) and the
reply says so. The one exception is opening a lock: an option or a reason sent hours ago opens nothing, because nobody may be there to relock; the wearer is told to ask again.
The poller reads up to 10 messages per round; more than that is dropped with a warning in the log.

## Ids of options (D173)

An action id is `scope:action:ident`. The ident is a row's id or a short word or number (`exemption:p3:new`, `wearer:plan_yes:1`). Both doors accept the same shape: `typed_actions._ACTION`
for a typed answer and `bot/action_buttons.DM_ACTION_TEMPLATE` for a Discord button. `tests/messaging/test_action_ids.py` checks every id in the source against both, because an id
that doesn't fit fails silently: the button is dropped, the typed answer refused.

## Long messages over Chaster (D176)

More than `CHASTER_CHUNK_CHARS` goes out in parts (`in_parts`): numbered, `CHUNK_PAUSE_SECONDS` apart, and cut before a heading or an empty line where that leaves a part at least
half full. Two messages of the same second were shown in the wrong order.

## No talk about faults (D177)

Owner, 2026-12-11: another wearer is never told that something broke. `no_faults.without_fault` turns a failure reply into an ordinary sentence for them; the error stays in the log.
A notice after a repair says only what is so now. What concerns their lock, health or consent is still said where it happens.

## Yes or no over Chaster (D191)

A message with exactly two options, one of them a "no" ("No", "Not alone"), goes without the numbered list: any yes or no answers it ("yeah", "not yet",
"yes sir"), and the numbers still work. Three or more options keep the list. Messages sent while the bot was off are answered without a note (D189); a lock
is still never opened late.
