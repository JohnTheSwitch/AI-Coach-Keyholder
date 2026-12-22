# visuals

Owner, 2026-11-17 ("I want all of these"): how the bot looks on Discord. Pure: no channel package, no database, no state.

## What is built

- **Coloured cards** (`style.py`, `KIND_STYLE`). A notification of a listed kind is sent as a coloured card when it goes to Discord anyway:
  a notice with buttons or an embed, or a plain notice for a user who reads notices on Discord. The heading (icon and name) is the message
  text, so a phone notification still says what it is; the card carries the whole text. A notice for a user who reads them in Chaster
  chat stays there: a card never moves a message to another channel. Since D117 (2026-12-05) its drawn picture (task, week, milestone)
  goes to Chaster chat as an image attachment (`messaging/README.md`). Unknown kinds and texts over 4,000 characters stay plain.
  A decided outcome is coloured by what it is (declined red, approved or verified green), whatever its kind.
- **Task cards** (`cards.py`, type `task`). An offer (a notice with buttons) of an obedience task, temptation, board, recovery task or
  training gets a picture: its name and its reward when it has exactly one.
- **The weekly card** (type `week`, built by `weekly_review.service.week_card`): the seven days (clean, missed, vacation, not counted yet)
  and tiles for check-ins, commitments, spot checks, lines and tokens. Only what the text of the review says too.
- **Progress bars** (`bar`): the Penalty Window status (`status`) shows the time served as a bar, from the same numbers it already gave.
- **Training and sleep under the week** (D115, owner 2026-12-05): the weekly card gets up to three panels when there is data: training
  per week for the last 6 weeks (done, moved, missed), top weights of lifts logged on 2+ days, and the week's Sleep Score bars. Each panel
  is drawn on its own; one that fails is left out and the rest stays.
- **Milestone card** (type `milestone`, D116): the number, what it counts and one line, in gold (`milestones/`).
- **Not the bot's profile.** Its Discord avatar and banner are the owner's own design; code never sets them (owner, 2026-11-18: an avatar
  and banner drawn here replaced his once and were taken out).

- **Lines card** (type `lines`, D276): a lines assignment shows its sentence in handwriting on ruled paper, and how many times.
- **The look** (D276, owner 2026-12-23, "Update the graphics"): drawn after his own avatar, a gold heart key on a chain over black. The
  icon of the kind hangs from that chain as a medallion, the key itself hangs on a milestone and on the week. Surfaces are flat and nearly
  black; gold is for the chain, tokens and what was earned. Every card is drawn at 3x and saved at 1.5x (1,350 pixels wide), with an icon per kind (obedience task padlock, temptation flame, task board checklist,
  recovery task arrows, training dumbbell). Charts follow the dataviz rules: hairline gridlines, thin columns with a gap
  between stacked parts, values on the caps, a legend wherever colour means something, and an icon on each day (check, cross, sun) so its
  state never rests on colour alone. The status colours (good, warning, critical, neutral) were checked for colour-blind separation and
  contrast on the plum surface of D121; the surface is darker now, so their contrast is higher. A task card's headline shrinks to fit up to three lines before it is cut.
- **Fonts**: Segoe UI on Windows, DejaVu on Linux, Arial on macOS, else Pillow's built-in font. Another PC without them draws the same
  content in a plainer face.

Pictures are drawn with Pillow at delivery, on this PC (about 0.2 s a card, 0.6 s for a full weekly card). A picture that cannot be drawn
is left out; the message still goes.

## Never drawn

The Trust score or level, the token pool, and anything about when the release comes or how close it is (philosophy 2.6,
release_engine/README.md). That is why there is no bar toward the next token or toward a release, and none for supervision, whose end
follows the Trust score.
