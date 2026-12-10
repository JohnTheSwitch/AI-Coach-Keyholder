# kinks: a kink profile and a shared task catalogue (D152)

**Question it answers:** which erotic tasks fit another wearer?

Owner, 2026-12-09: "I want the system to be highly adaptable to different people's kinks". He chose "Kink profile + catalogue". Writing
every task by hand (`custom_tasks/`) does not scale past a couple of wearers.

- **Profile, in the wearer's DM or Chaster messages:** 22 areas (`catalogue.py` `AREAS`), each `love`, `like`, `maybe` or `limit`:
  `kinks love bondage discipline`, `kinks limit feminization`; `kinks` shows it. The questionnaire is sent once while the profile is empty
  (an extra tick of their runtime, queued, so quiet hours hold it).
- **Several lines in one message** work (D157: the questionnaire's own example was refused), and so do common other words ("plugs",
  "pup", "chores"). An unknown word is named; an unknown LIMIT is kept among their hard limits (`custom_tasks`, `limits`), never lost.
- **Catalogue:** generic tasks tagged by area and gear group (`GROUPS`: a task fits when they own one piece of each group). Their daily
  erotic task (`ObedienceTasks._pick_custom`) draws from their approved custom tasks plus the catalogue tasks of areas they love or like,
  their gear and "alone" only, never one they rejected. `kink tasks` lists what fits; `kink reject <n>` / `kink allow <n>`.
- **Consent first:** a limit, a lower rating and a rejection apply at once, also while locked (a switch-off waits 24 hours, but withdrawn
  consent never does).
- `erotic tasks on` waits until a custom task is approved or a catalogue task fits.
- **The owner reads it:** `py -m cli tenants limits <tenant> --owner-id <you>` shows the profile beside limits, gear and custom tasks (also
  for a wearer who joined over Chaster, who was refused there before).

Rules every catalogue task keeps (tested in `tests/kinks/`): private and alone at home; the photo never shows a face and says what it shows;
nothing that leaves marks (clips 3 minutes, "never longer"; light swats, "no marks"); bondage always escapable (keys and buckles within
reach); nothing with breath, alcohol, holding or going outside; none of the owner's own gear names (pieces by role).

Areas without tasks yet (humiliation, feminization, roleplay) can be rated; they give no tasks until a section is written. New areas
become new sections of `CATALOGUE`. Generic gear pieces for it were added to `obedience.service.GEAR` (wand, clothespins, straps,
handcuffs, sleeve, pup hood, butt plug, dildo).

Tables `kink_profile` and `kink_task_rejections` (migration 119), written only by `service.py`. Events `kinks.profile_changed`,
`kinks.task_rejected`, `kinks.task_allowed`. Not wired for the owner: his catalogue (`obedience/`) is his own. Not built: punishments drawn
from a profile (a wearer who likes impact or clips "mainly as a punishment" rates them `maybe` for now), and model context from the profile.

## Shaped around them (D163)

- **Areas** `nudity` (being ordered naked, in underwear or in only a collar, at home and alone) and `oral`; `cbt` has light tasks now. 22 areas.
- **Combinations:** `KinkTask.also` names the other areas a task touches; it is given only when they love or like every one of them.
- **Gym at home:** groups `treadmill`, `rower`, `weights`, `bands`, `bike`. The pieces are gear (`gear add treadmill`) and are also read from a message that
  names them with a home gym (`system/wearer_words.py gym_from_words`). The owner's gear list does not show them.
- **How often:** `weight`: love 3, like 1, plus 1 for each loved area in a combination; a task written for them 4. Never two days from the same area when
  another is left, and only what fits into the minutes they are still alone (`obedience/README.md`).
- **New tasks go at the end of `CATALOGUE`:** `kink reject <number>` counts from the top.
- `rate_new` reads an old `kinks ...` line again for areas they never rated; `wanting_gear` names what they love but have no piece for.

## Kinks in full sentences (D160)

`KinkProfile.rate` takes levels read from the wearer's sentences (`system/wearer_words.py`): "really enjoy" = love, "enjoy" / "somewhat enjoy" = like,
"don't really enjoy" or "but not too often" = maybe, "off limits" = limit. A plain "enjoy" does not lower a love, and nothing read from a sentence
lifts a limit. What fits no area goes to `limits` in their own words.
