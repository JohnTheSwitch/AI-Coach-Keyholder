"""
kinks/catalogue.py

D152 (owner, 2026-12-09: "I want the system to be highly adaptable to different people's kinks"): the kink areas a wearer rates, and the
shared catalogue of generic tasks, each tagged by its area and the gear it needs.

Rules every task here keeps, whoever it is for (philosophy 6 and the owner's limits for the system):
- private and at home, alone ("alone" mode only); nothing public, nothing that reaches family or work life;
- the photo never shows a face or anything identifying, and says exactly what it shows;
- nothing that leaves marks; clips and clothespins for minutes, never longer;
- bondage can always be undone by the wearer at once: keys and buckles in reach, never anything that holds them stuck;
- nothing with breath, blood, alcohol or drugs; nothing that needs a second person.
None of the owner's own gear names or tasks: pieces are named by role (obedience.service.ROLE).

`needs` names gear GROUPS: a task fits when the wearer owns at least one piece of each group.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["AREAS", "GROUPS", "KinkTask", "CATALOGUE", "BY_KEY"]

# area: (name the wearer types, what it covers). Ordered as asked.
AREAS: dict[str, tuple[str, str]] = {
    "chastity": ("chastity", "cage tasks, showing and checking the cage"),
    "discipline": ("discipline", "rules, corrections and being kept in line"),
    "protocol": ("protocol", "kneeling, posture, positions and small rituals"),
    "service": ("service", "chores and service done as an order"),
    "bondage": ("bondage", "self-bondage you can always get out of at once"),
    "collar": ("collar", "wearing a collar, in private only"),
    "anal": ("anal", "butt plug and dildo tasks"),
    "vibration": ("vibration", "vibrators and wands, used on or around the cage"),
    "edging": ("edging", "edging and denial while locked"),
    "sensory": ("sensory", "blindfold, silence and stillness"),
    "impact": ("impact", "light self-spanking that leaves no marks"),
    "clips": ("clips", "clothespins and nipple clamps, a few minutes at a time"),
    "watersports": ("watersports", "pee play, private and in the bathroom only"),
    "pet_play": ("pet play", "pup, pet or furry play, private"),
    "writing": ("writing", "lines, journaling and confessions"),
    "exercise": ("exercise", "short exercise given as an order"),
    "humiliation": ("humiliation", "private verbal humiliation"),
    "feminization": ("feminization", "feminization"),
    "cbt": ("cbt", "cock and ball torture"),
    "roleplay": ("roleplay", "scenes and roles"),
    "nudity": ("nudity", "being ordered naked, or in underwear or only a collar, at home and alone"),          # D163
    "oral": ("oral", "practice on your dildo with your mouth"),
    "gagging": ("gagging", "deepthroat practice on your dildo, gagging allowed"),          # owner, 2026-12-20: a wearer loves it
}

GROUPS: dict[str, frozenset[str]] = {
    "plug": frozenset({"butt_plug", "deep_diver", "bijou_small", "bijou_large", "gildo_27", "plug_joy_medium", "rimfire_s"}),
    "dildo": frozenset({"dildo", "dildo_purple", "dildo_big"}),
    "vibrator": frozenset({"wand", "sleeve", "deep_diver"}),
    "wand": frozenset({"wand"}),
    "restraint": frozenset({"straps", "handcuffs", "leather_cuffs", "toy_cuffs", "bondage_harness", "rope_cotton", "rope_hemp"}),
    # A wearer's note (2026-12-10): handcuffs are for wrists; an ankle or thigh task needs something that fits there.
    "ankle_straps": frozenset({"straps", "leather_cuffs", "toy_cuffs", "rope_cotton", "rope_hemp"}),
    "bondage_straps": frozenset({"straps", "rope_cotton", "rope_hemp"}),
    "collar": frozenset({"collar", "bondage_harness"}),
    "blindfold": frozenset({"blindfold"}),
    "clips": frozenset({"clothespins", "clamps"}),
    "clothespins": frozenset({"clothespins"}),
    "clamps": frozenset({"clamps"}),
    "pup_hood": frozenset({"pup_hood"}),
    "vibrating_plug": frozenset({"deep_diver"}),                                                                  # D163
    "treadmill": frozenset({"treadmill"}), "rower": frozenset({"rower"}), "weights": frozenset({"weights"}), "bands": frozenset({"bands"}),
    "bike": frozenset({"exercise_bike"}),
}

ALONE = frozenset({"alone"})


@dataclass(frozen=True)
class KinkTask:
    key: str
    area: str
    text: str                                # the Chaster task: what to do and exactly what the photo shows
    needs: frozenset = frozenset()           # GROUPS names
    modes: frozenset = ALONE
    also: frozenset = frozenset()            # D163: other areas it touches; given only when they love or like every one of them


def _t(area: str, n: int, text: str, *needs: str, also: tuple = ()) -> KinkTask:
    return KinkTask(f"kink:{area}:{n}", area, text, frozenset(needs), also=frozenset(also))


CATALOGUE: tuple[KinkTask, ...] = (
    # chastity
    _t("chastity", 1, "Kneel and hold your lockbox in both hands for 3 minutes, thinking about who decides when it opens. "
                      "Photo: the closed lockbox in your hands, nothing above the chest."),
    _t("chastity", 2, "Clean your cage carefully without unlocking it, then dry it. Photo: the clean cage, nothing else."),
    _t("chastity", 3, "Write on a piece of paper: \"Locked and grateful\" and today's date. Photo: the paper beside your locked cage."),
    # discipline
    _t("discipline", 1, "Stand in a corner, hands behind your back, for 10 minutes without moving. Photo: the corner from behind, "
                        "nothing above the shoulders."),
    _t("discipline", 2, "Write one rule you broke this week, or one you find hard, and how you'll keep it. Photo: the paper, your "
                        "handwriting only."),
    _t("discipline", 3, "Kneel upright for 10 minutes, hands on your thighs, eyes down. Photo: your knees and hands on the floor."),
    # protocol
    _t("protocol", 1, "Practise your inspection position for 5 minutes: kneeling, knees apart, hands behind your head. Photo: from the "
                      "neck down, from the side."),
    _t("protocol", 2, "Before bed, kneel beside it for 2 minutes and say out loud what you did well and badly today. Photo: your knees "
                      "beside the bed."),
    _t("protocol", 3, "Hold a waiting position for 10 minutes: kneeling, sitting back on your heels, palms up on your thighs. Photo: "
                      "your hands and knees."),
    # service
    _t("service", 1, "Clean one room properly as an order: tidy, dust, floor. Photo: the finished room, no people in it."),
    _t("service", 2, "Fold and put away all your clean laundry, neatly. Photo: the folded pile or the closed drawer."),
    _t("service", 3, "Clean the bathroom sink and mirror until they shine. Photo: the sink, nobody in the mirror."),
    # bondage: always escapable
    _t("bondage", 1, "Strap or cuff your ankles together and stay kneeling for 15 minutes. Keys and buckles within reach of your hands "
                     "the whole time. Photo: your bound ankles, with the key or buckle visible.", "ankle_straps"),
    _t("bondage", 2, "Restrain your wrists in front of you and kneel for 10 minutes, keys in your hand. Photo: your restrained wrists "
                     "with the key.", "restraint"),
    _t("bondage", 3, "Strap each thigh to its calf (knees bent, a kneel) for 10 minutes; buckles facing out, where your hands reach. "
                     "Photo: one strapped leg.", "bondage_straps"),
    _t("bondage", 4, "Strap or cuff your ankles and wear your collar while you read or listen to something for 20 minutes. Keys within reach. "
                     "Photo: your bound ankles and the key or buckle.", "ankle_straps", "collar"),
    # collar
    _t("collar", 1, "Put on your collar alone at home and wear it for 30 minutes while you do something ordinary. Photo: the collar "
                    "on, from the chin down.", "collar"),
    _t("collar", 2, "Kneel, put your collar on, and say out loud why you wear it. Take it off after 10 minutes. Photo: the collar "
                    "in your hands.", "collar"),
    # anal
    _t("anal", 1, "Wear your plug, with plenty of lube, for 30 minutes at home while you go about something ordinary. Photo: the plug before you put it "
                  "in, beside your cage.", "plug"),
    _t("anal", 2, "Kneel with your plug in, with plenty of lube, for 15 minutes, hands behind your back. Photo: your kneeling legs from the side, nothing "
                  "above the waist.", "plug"),
    _t("anal", 3, "Use your dildo slowly, with plenty of lube, for 10 minutes while locked; stop if you get close. Photo: the clean dildo afterwards.", "dildo"),
    # vibration (on or around the cage; stop before the edge unless an edging task says otherwise)
    _t("vibration", 1, "Hold your vibrator against your cage for 5 minutes on a low setting; stop if you get close. Photo: the "
                       "vibrator beside your locked cage.", "vibrator"),
    _t("vibration", 2, "Wand on your cage for 3 rounds of 1 minute, a minute's pause between. Photo: the wand on the bed, cage in "
                       "view.", "wand"),
    # edging
    _t("edging", 1, "Edge three times while locked (vibrator or anything that works through the cage), then stop for good. Photo: "
                    "your locked cage afterwards.", "vibrator"),
    _t("edging", 2, "Edge once, then kneel for 5 minutes and let it fade. Write down how close you got (1-10). Photo: the paper "
                    "with your number.", "vibrator"),
    # sensory
    _t("sensory", 1, "Blindfold on, lie still on your back for 15 minutes in silence. Photo: the blindfold on the bed afterwards.",
       "blindfold"),
    _t("sensory", 2, "Kneel blindfolded for 10 minutes, hands behind your back, listening only. Photo: your knees and hands from "
                     "behind.", "blindfold"),
    _t("sensory", 3, "Ten minutes with your phone away, sitting on the floor in silence, thinking about your lock. Photo: your phone "
                     "face down beside your knees, taken before you start."),
    # impact: light, no marks
    _t("impact", 1, "Give yourself 10 light open-hand swats on each cheek, light enough to leave no marks, counting out loud. "
                    "Photo: your hand flat on your thigh afterwards."),
    _t("impact", 2, "Bend over the bed and give yourself 20 light swats, counting, pausing after every five. No marks. Photo: the "
                    "edge of the bed."),
    # clips: minutes only
    _t("clips", 1, "Put two clothespins on the soft inside of your thighs for 3 minutes, then take them off. Never longer. Photo: the "
                   "clothespins on your thighs.", "clothespins"),
    _t("clips", 2, "Nipple clamps on for 3 minutes while you kneel upright, then off. Never longer. Photo: the clamps on, from the "
                   "chin down.", "clamps"),
    # watersports: bathroom only, never holding
    _t("watersports", 1, "Before your next shower, kneel in the empty shower or tub and pee while kneeling, then shower. Photo: your "
                         "knees on the shower floor."),
    _t("watersports", 2, "In the shower, pee standing with your hands behind your head, then wash. Photo: the wet shower floor and "
                         "your feet."),
    # pet play
    _t("pet_play", 1, "Collar on, crawl on all fours around the room twice, then sit like a good pup for 5 minutes. Photo: your "
                      "hands on the floor, the collar in view if you can, no face.", "collar"),
    _t("pet_play", 2, "Pup hood on, kneel and beg (hands up like paws) for 3 minutes. Photo: from the side, the hood from behind "
                      "only.", "pup_hood"),
    _t("pet_play", 3, "Eat your next snack from a bowl on the floor, kneeling, no hands. Photo: the empty bowl."),
    # writing
    _t("writing", 1, "Write 20 times by hand: \"I obey because I want to.\" Photo: the page."),
    _t("writing", 2, "Write a short confession: one thing you wanted to do this week and didn't because you're locked. Photo: the "
                     "page."),
    # exercise
    _t("exercise", 1, "20 squats, 10 push-ups (knees allowed) and a 30-second plank, as an order. Photo: your feet on the floor "
                      "afterwards."),
    _t("exercise", 2, "Hold a wall sit for 3 times 30 seconds, kneeling for a minute between. Photo: your knees against the wall."),
    # ---- D163 (2026-12-10). New tasks go at the end: `kink reject <number>` counts from the top.
    # nudity: at home and alone, curtains closed, every camera off; the photo shows clothes, never them
    _t("nudity", 1, "Strip completely and stay naked for 45 minutes while you do what you'd do anyway. Curtains closed, every camera off. Photo: "
                    "your folded clothes."),
    _t("nudity", 2, "Nothing on but your collar for 45 minutes of ordinary things. Curtains closed, every camera off. Photo: your folded clothes.",
       "collar", also=("collar",)),
    _t("nudity", 3, "Strip to your underwear and stay like that for 45 minutes. Curtains closed, every camera off. Photo: your folded clothes."),
    _t("nudity", 4, "Stand naked in front of a mirror for 5 minutes, hands behind your head, and look at your locked cage the whole time. Photo: your "
                    "folded clothes.", also=("chastity",)),
    _t("nudity", 5, "Naked, on all fours: crawl from one end of your home to the other and back, three times, slowly. Curtains closed. Photo: your hands "
                    "on the floor.", also=("pet_play",)),
    _t("nudity", 6, "Kneel naked in your collar for 10 minutes, hands behind your back, and wait as if I could walk in. Photo: your folded clothes.",
       "collar", also=("collar", "discipline")),
    # oral: they hold it themselves, nose free, nothing that gags
    _t("oral", 1, "On your knees: suck your dildo slowly for 5 minutes. Hold it yourself, keep your nose free, stop before you gag. Photo: the clean "
                  "dildo afterwards.", "dildo"),
    _t("oral", 2, "You don't get a say in this one: take your dildo in your mouth as deep as you comfortably can, 10 times, slowly. Hold it yourself and "
                  "pull back before you gag. Photo: the clean dildo afterwards.", "dildo"),
    _t("oral", 3, "Collar on, kneel, and keep the tip of your dildo in your mouth for 3 minutes. Hold it yourself, nose free. Photo: the collar and the "
                  "clean dildo side by side.", "dildo", "collar", also=("collar",)),
    # gagging (owner, 2026-12-20: "If there's no gagging, make it for him. For example deepthroating some dildo"): they always hold it
    # themselves, nose free, and pull out at once when it's too much; a gag is allowed, never a held one.
    _t("gagging", 1, "Kneel and deepthroat your dildo, slowly, as deep as you can, 15 times. A gag is allowed; pull out at once if it's too much and "
                     "pause between. Hold it yourself, nose free. Photo: the clean dildo afterwards.", "dildo", also=("oral",)),
    _t("gagging", 2, "Collar on, kneel: take your dildo in until you gag, pull out, pause, 10 times. Hold it yourself, nose free; stop at once if you "
                     "feel sick. Photo: the collar and the clean dildo side by side.", "dildo", "collar", also=("oral", "collar")),
    # cbt: light and short, no marks, over in minutes
    _t("cbt", 1, "Flick your balls 10 times with one finger, counting out loud. Light only, no marks; stop if it's more than a sting. Photo: your locked "
                 "cage afterwards."),
    _t("cbt", 2, "Tug your locked cage down gently 20 times, counting out loud. Gentle only, no marks; stop if anything pinches. Photo: your locked cage "
                 "afterwards.", also=("chastity",)),
    _t("cbt", 3, "Wrap an ice cube in a cloth and hold it against your balls 3 times for 20 seconds, with a minute between. Never bare ice, no marks. "
                 "Photo: the cloth and the ice."),
    # anal
    _t("anal", 4, "Plug in, with plenty of lube, and work at your desk with it for 30 minutes. Sit down on it every time. Photo: the clean plug "
                  "afterwards.", "plug"),
    _t("anal", 5, "Ride your dildo slowly for 10 minutes with plenty of lube, cage on, hands off it. Stop if you get close. Photo: the clean dildo "
                  "afterwards.", "dildo", also=("chastity",)),
    _t("anal", 6, "Naked, plug in with plenty of lube, on all fours for 10 minutes. Curtains closed. Photo: the clean plug afterwards.", "plug",
       also=("nudity",)),
    # vibration
    _t("vibration", 3, "Vibrating plug in, with plenty of lube, on a low setting: lie on your back for 15 minutes, hands off your cage. Photo: the clean "
                       "plug afterwards.", "vibrating_plug", also=("anal",)),
    _t("vibration", 4, "Cuff or strap your ankles together, key and buckle within reach, and hold the wand on your cage for 5 minutes on its lowest "
                       "setting. Stop if you get close. Photo: the wand and the key.", "wand", "ankle_straps", also=("bondage",)),
    # edging
    _t("edging", 3, "Wand on your cage: get close 5 times, with a minute of nothing between, then put it away. No finish. Photo: the wand, put away.",
       "wand"),
    _t("edging", 4, "Plug in, with plenty of lube, and the wand on your cage: get close 3 times, then stop for good. Photo: the clean plug beside the "
                    "wand.", "plug", "wand", also=("anal", "vibration")),
    _t("edging", 5, "Collar on, kneeling: get close 3 times, and each time you stop, say out loud who decides. Photo: the collar beside the vibrator.",
       "vibrator", "collar", also=("collar",)),
    # chastity
    _t("chastity", 4, "Kneel and say out loud, ten times: \"My cage stays on until I'm allowed out.\" Mean it by the tenth. Photo: your knees on the floor."),
    _t("chastity", 5, "Write five honest sentences about how being locked feels today. Photo: the page.", also=("writing",)),
    # exercise, with what they have at home
    _t("exercise", 3, "Treadmill: 20 minutes of brisk walking, as an order. Photo: the display.", "treadmill"),
    _t("exercise", 4, "Rowing machine: 3 rounds of 5 minutes, a minute's rest between. Photo: the display.", "rower"),
    _t("exercise", 5, "Weights: 3 sets of 12 goblet squats, 12 rows per arm and 12 shoulder presses. Photo: the weights on the floor.", "weights"),
    _t("exercise", 6, "Bands: 3 sets of 15 rows, 15 chest presses and 15 side steps each way. Photo: the band.", "bands"),
    _t("exercise", 7, "Exercise bike: 15 minutes at a pace you can just hold a sentence at. Photo: the display.", "bike"),
    _t("exercise", 8, "Naked except for your shoes: 3 rounds of 15 squats, 10 push-ups (knees allowed) and a 30-second plank. Curtains closed. Photo: "
                      "your shoes.", also=("nudity",)),
    _t("exercise", 9, "Plug in, with plenty of lube: 2 rounds of 20 slow squats and a 30-second plank. Photo: the clean plug afterwards.", "plug",
       also=("anal",)),
    _t("exercise", 10, "Treadmill in your underwear: 15 minutes, as fast as you can walk, thinking about who sent you there. Curtains closed. Photo: the "
                       "display.", "treadmill", also=("nudity",)),
    # pet play and watersports
    _t("pet_play", 4, "Be a pup for 20 minutes: collar on, all fours whenever you move, no words, only barks. Photo: your hands on the floor, no face.",
       "collar", also=("collar", "roleplay")),
    _t("watersports", 3, "In the shower, on all fours like a pup: lift a leg, pee, then wash everything. Photo: the wet shower floor.", also=("pet_play",)),
)

BY_KEY: dict[str, KinkTask] = {t.key: t for t in CATALOGUE}
