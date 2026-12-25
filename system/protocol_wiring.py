"""
system/protocol_wiring.py

Builds the protocol ladder (protocol/) for the owner (owner, 2026-11-16; autonomous queue A2-A4) and the address fragment for the voice.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from infrastructure.pass_errors import log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.protocol")


def window_left_hours_for(core):
    from penalty_engine.models import PenaltyWindowStatus
    from penalty_engine.window import remaining_active_hours
    from system.penalty_policy import make_penalty_engine
    penalties = make_penalty_engine(core)

    def left(now):
        # Live, 2026-12-02 06:25: an exemption's pause read as "no window" and sent "Window's over. Good boy" mid-window. A paused
        # (frozen) window is still the window: the praise, temptations and the address all wait for its real end.
        window = penalties.get_active_or_frozen_penalty_window()
        if window is None or window.status not in (PenaltyWindowStatus.ACTIVE, PenaltyWindowStatus.FROZEN):
            return None
        return remaining_active_hours(window, now)

    return left


def build_address_provider(core):
    from conversation_engine.context_providers.address_provider import AddressContextProvider
    from obedience.service import get_verified_task_ids_since
    from infrastructure.time_format import iso
    left = window_left_hours_for(core)
    return AddressContextProvider(window_active=lambda now: left(now) is not None,
                                  praise_earned=lambda user_id, now: bool(get_verified_task_ids_since(core, user_id, iso(now - timedelta(hours=24)))))


PLUGS = ("bijou_large", "plug_joy_medium", "gildo_27", "butt_plug", "rimfire_s", "bijou_small", "deep_diver")
CUFFS = ("leather_cuffs", "toy_cuffs", "handcuffs")


def what_fits(*, obedience, check_ins, kinks=None, workouts=lambda: True):
    """D299: what the program may use for this wearer (protocol.program.Can). `kinks`: another wearer's profile, where only what they love or
    like is used; None is the owner, whose gear is his own choice."""
    from obedience.service import GYM, effective
    from protocol.program import Can

    def likes(*areas) -> bool:
        if kinks is None:
            return True
        levels = kinks.levels()
        return all(levels.get(a) in ("love", "like") for a in areas)

    def can() -> Can:
        owned = effective(obedience.owned_gear()) if obedience is not None else frozenset()
        his = kinks is None

        def piece(keys, words) -> str | None:
            found = next((k for k in keys if k in owned), None)
            if found is None:
                return None
            name = obedience.gear_name(found)
            return words.get(found) or f"your {name}"

        named = {"bijou_large": "the clear Bijou", "toy_cuffs": "the fluffy cuffs", "leather_cuffs": "the leather cuffs"} if his else {}
        plug = piece(PLUGS, named) if likes("anal") else None
        wear = ()
        if likes("bondage"):
            wear += ("the bondage harness on, cuffs open",) if "bondage_harness" in owned else ()
            wear += ("a chest harness in your rope, shears in reach",) if {"rope_cotton", "rope_hemp"} & owned else ()
        if likes("collar") and "collar" in owned and not his:
            wear += ("your collar on, nothing attached to it",)
        if likes("nudity"):
            wear += ("wearing nothing else",)
        vibrator = None
        if likes("vibration"):
            if "deep_diver" in owned and likes("anal"):
                name = "the Deep Diver" if his else f"your {obedience.gear_name('deep_diver')}"
                vibrator = f"{name} in, vibrating, lying down, hands off the cage. Photo of the plug base only. 20 minutes."
            elif {"wand", "sleeve"} & owned:
                name = obedience.gear_name("wand" if "wand" in owned else "sleeve")
                vibrator = (f"your {name} resting against the cage on a low setting, hands off, 3 rounds with a pause between, 15 minutes in all, no "
                            "cumming. Photo of the vibrator beside your cage.")
        return Can(photos=check_ins.photos_on(), photos_of_tasks=obedience is None or obedience.photos(), workouts=bool(workouts()),
                   plug=None if plug is None else plug + (", with plenty of lube," if not his else ""),
                   cuffs=piece(CUFFS, named) if likes("bondage") else None, wear=wear, blindfold="blindfold" in owned and likes("sensory"),
                   vibrator=vibrator, toys=bool(owned - GYM - {"airpods", "leash", "padlocks"}))

    return can


def build_protocol(core, *, user_id, check_ins, window_cfg, paused, todays_task_open, enabled=lambda: True, obedience=None, kinks=None,
                   workouts=lambda: True, held_from=lambda now: None, may_offer=None, switch=None):
    from database.database import Database
    from lines.service import LineService
    from obedience.service import get_program_tasks, plan_program_task, set_program_text
    from protocol.service import ProtocolLadder, Ports
    from supervision.checkins import get_duty_misses
    lines = LineService(core, user_id=user_id)

    def day_ok(day) -> bool:
        if obedience is None or day.weekday() in obedience.task_free_weekdays:
            return False
        return not (workouts() and obedience.training is not None and obedience.training.is_training_day(day))

    ladder = ProtocolLadder(core, user_id=user_id, ports=Ports(
        local=window_cfg.local, to_utc=window_cfg.to_utc, quiet_end=window_cfg.quiet_end, quiet_start=window_cfg.quiet_start, paused=paused,
        open_lines=lambda: lines.open_lines(user_id), todays_task_open=todays_task_open, window_left_hours=window_left_hours_for(core),
        open_duty=check_ins.open_duty, duty_misses=lambda since: get_duty_misses(core, user_id, since), enabled=enabled,
        can=what_fits(obedience=obedience, check_ins=check_ins, kinks=kinks, workouts=workouts), held_from=held_from,
        plan_task=None if obedience is None else (lambda day, key, text, at, now: plan_program_task(core, user_id, day, key, text, at, now)),
        tasks=lambda lo, hi: get_program_tasks(core, user_id, lo, hi), set_text=lambda row_id, text: set_program_text(core, user_id, row_id, text),
        slot=(lambda day, minutes, now: None) if obedience is None else obedience.program_slot, day_ok=day_ok,
        training_open=(lambda now: False) if obedience is None else (lambda now: obedience.day_still_open(now, workouts=bool(workouts()))),
        may_offer=may_offer, switch=switch, said=lambda since, now: [t for _at, t in Database(core.db_path, core=core).get_user_messages_between(since, now)]))
    check_ins.inspection, check_ins.photo_words, check_ins.photo_within = ladder.inspection, ladder.photo_words, ladder.photo_within
    if obedience is not None:
        obedience.training_first = ladder.training_first
    return ladder


async def protocol_loop(ladder, clock, *, interval_seconds: float = 120.0) -> None:
    import asyncio
    while True:
        try:
            await asyncio.to_thread(ladder.tick, clock.now())
        except asyncio.CancelledError:
            raise
        except Exception:
            log_pass_failure(logger, "The protocol pass failed; it continues.")
        await asyncio.sleep(interval_seconds)
