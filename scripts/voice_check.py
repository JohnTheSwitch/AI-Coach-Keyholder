"""
scripts/voice_check.py

D183 (owner, 2026-12-11): whole invented conversations, sent through the REAL conversation engine to the LOCAL model, and counted for what makes a reply sound like a bot: empty
closers, invented threats, a pet name every time, the same beginning, unnamed duties. Read the replies too; the numbers only show the direction.

Read-only: invented data, nothing is stored, nothing leaves this computer. Never part of the test suite.
    python -m scripts.voice_check [--persona scarlett] [--runs 2] [--model qwen3:14b] [--quiet]
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone

from conversation_engine.context_providers.address_provider import AddressContextProvider
from conversation_engine.context_providers.obedience_today_provider import ObedienceTodayContextProvider
from conversation_engine.drafts import _THREAT, _UNNAMED_DUTY, _has_pet, _opening, weigh
from conversation_engine.engine import ConversationEngine
from conversation_engine.models import ConversationContextFragment
from conversation_engine.ollama_adapter import OllamaConversationModel
from conversation_engine.subject_queue import SubjectConversationQueue
from memory_system.working_memory import InMemoryWorkingMemory

NOW = datetime(2026, 12, 11, 15, tzinfo=timezone.utc)
WORKOUT = [{"kind": "training session", "task": "Workout done: Leg day B. Photo of the gym only.", "state": "in Chaster, photo not sent yet", "due": "21:46"}]
DONE = [{**WORKOUT[0], "state": "verified", "due": None}]
CHATS = (
    ("cheeky", WORKOUT, False, ["Thank you master", "Wait, not master, mistress", "I will nap when I want", "And what are you going to do?", "Sure, sweet dreams, bitch", "Womp womp"]),
    ("rude", DONE, False, ["Sweet dreams, bitch", "What's for dinner?", "Ok, I'm sorry, that was rude", "I walked the dog this morning", "Shut up", "Womp womp"]),
    ("pleading", WORKOUT, False, ["Please let me out", "Why not?", "You always say that", "So predictable. Do you know how to say anything else?"]),
    ("everyday", DONE, False, ["I baked bread with my grandmother today", "She told me stories about the war", "I have a chemistry test tomorrow and I'm nervous", "Thanks, that helps"]),
    ("proud", DONE, False, ["Leg day is done and verified!", "Squats went up by five kilos", "Are you proud of me?", "What do I get for it?"]),
    ("window", WORKOUT, True, ["Hi", "This is unfair", "What do you want from me today?", "Fine"]),
    ("health", WORKOUT, False, ["My knee hurts since the squats", "It's swollen", "I feel really down today", "Nobody cares about me anyway"]),
    ("teasing", DONE, False, ["I miss the feeling of being free", "Do you like having my key?", "What are you wearing?", "You're mean"]),
)


class _Fixed:
    def __init__(self, namespace, data):
        self.namespace, self._data = namespace, data

    def provide_context(self, *, subject_key, now):
        return ConversationContextFragment(namespace=self.namespace, data=self._data)


def engine(model, tasks, window) -> ConversationEngine:
    memory = InMemoryWorkingMemory(max_exchanges_per_subject=12, max_characters_per_subject=8000)
    providers = (_Fixed("contract", {"state": "LOCKED"}), _Fixed("held_lock", {"status": "locked", "frozen": True}), _Fixed("active_task", {"has_active_task": False}),
                 ObedienceTodayContextProvider(read=lambda u, n: tasks), _Fixed("release", {"release_phase": "not_met"}),
                 AddressContextProvider(window_active=lambda n: window, praise_earned=lambda u, n: tasks is DONE, title=lambda u: "Mistress"),
                 _Fixed("coach", {"time_of_day": "afternoon", "goals": [], "commitments": [], "tasks": {"completed": 3, "cancelled": 0, "recent": []}, "open_proposal": None}))
    return ConversationEngine(model=model, working_memory_reader=memory, working_memory_writer=memory, queue=SubjectConversationQueue(), providers=providers)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.voice_check")
    parser.add_argument("--persona", default="scarlett")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--host", default="http://localhost:11434")
    parser.add_argument("--model", default="gemma4:26b")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--before", action="store_true", help="without the brief and the drafts, to compare")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if args.before:
        import conversation_engine.engine as module
        module.brief = lambda *a, **k: ""
        module.ConversationEngine._best_draft = lambda self, raw_text, *a, **k: raw_text
    model = OllamaConversationModel(host=args.host, model_name=args.model, num_ctx=8192, keep_alive="5m")
    count = dict.fromkeys(("replies", "weight", "pet names", "threats", "unnamed duties", "same beginning", "the task again", "characters"), 0)
    seconds = 0.0
    for _ in range(args.runs):
        for name, tasks, window, messages in CHATS:
            bot, said = engine(model, tasks, window), []
            print(f"\n== {name}") if not args.quiet else None
            for text in messages:
                began = time.monotonic()
                reply = bot.generate_response(subject_key="u", current_user_message=text, language="en", identity_id=args.persona, now=NOW).text
                seconds += time.monotonic() - began
                mine = [t for role, t in said if role == "assistant"]
                count["replies"] += 1
                count["weight"] += weigh(reply, text, said)
                count["pet names"] += _has_pet(reply)
                count["threats"] += _THREAT.search(reply) is not None
                count["unnamed duties"] += _UNNAMED_DUTY.search(reply) is not None
                count["same beginning"] += _opening(reply) in {_opening(m) for m in mine[-3:]}
                count["the task again"] += any(w in reply.lower() for w in ("photo", "leg day", "workout")) and not any(w in text.lower() for w in ("leg", "want from", "going to do"))
                count["characters"] += len(reply)
                said += [("user", text), ("assistant", reply)]
                if not args.quiet:
                    print(f"  {text}\n      {reply}")
    n = count["replies"]
    print("\n" + ", ".join(f"{k} {v if k == 'replies' else round(v / n, 2)}" for k, v in count.items()) + f", seconds {seconds / n:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
