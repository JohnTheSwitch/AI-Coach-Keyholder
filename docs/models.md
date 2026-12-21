# Recommended local models

Which Ollama model to use for your graphics card, so you don't have to guess (owner's policy, 2026-12-20: keep several recommendations up
to date, one per VRAM size). Set the chat model with `OLLAMA_MODEL` in your `.env`; the picture reader is fixed in code
(`system/sleep_photo_wiring.py`, `SLEEP_PHOTO_MODEL`).

**Last reviewed: 2026-12-20** (Ollama 0.40.25). Reviewed monthly; see "Keeping this list current" below.

## Chat model (conversation, check-in judging, replies)

| Your GPU memory | Recommended | Size | Status here |
|---|---|---|---|
| none (CPU only) or under 8 GB | `llama3.1` (8B) | 4.9 GB | Works; the old default. Slow on CPU (a reply can take a minute) and noticeably weaker at staying in character. |
| 8 GB | `llama3.1` (8B) | 4.9 GB | Works; fits with room for the picture reader. |
| 12 GB | `qwen3:14b` | 9.3 GB | Used daily from D102 to D184. Good; the bot turns its thinking off itself. |
| 16 GB | `gemma4:26b` | 18 GB | **Used daily since 11 Dec 2026** (D184). A mixture-of-experts model: a little of it runs from RAM, still quick on an RTX 5080 16 GB with 32 GB RAM. Best tone and rule-following so far. |
| 24 GB or more | `gemma4:26b` | 18 GB | Fits whole in VRAM, so faster. `inkling-2-mini` (19 GB) is a candidate, not compared yet. |

"Status here" means what the maintainer's own install ran. A model only moves up the table after a comparison on the real conversation
(see below), never because it is newer.

## Picture reader (Sleep Score, Duolingo, workout screenshots, the seal check)

`qwen3-vl:8b-instruct` (6.2 GB) for every size. With 8-12 GB the chat model and the reader take turns in memory: the first reply after a
picture is slower, nothing breaks. Gaming mode (`gaming`, D248) unloads both.

## Keeping this list current

Once a month (or when a notable model comes out):

1. Look at the Ollama library for new chat and vision models in each size above.
2. For a candidate, run the same week of real conversation through it and the current model, on a copy of the database, never the live
   one: the replies are compared for staying in character, following the rules in the prompt (no promises the code doesn't keep, no
   release hour, health first), English quality, and speed. `test_llm.py` checks only that a model answers with tools at all.
3. Only a clear win replaces a row; record the date, the model and why in this file and the roadmap.

## When gemma is slow (2026-12-21)

gemma4:26b does not fit whole in 16 GB of VRAM; its rest runs on the CPU. With the CPU busy (a video encode at 100%) it read a long prompt at 63 tokens/s (97 s), where qwen3:14b, wholly on the GPU, read 3,600 tokens/s. So after a timeout, or a long prompt read slower than 300 tokens/s, qwen3:14b answers for 20 minutes, then gemma is tried again (`conversation_engine/ollama_adapter.py`, `SLOW_FALLBACK` in `cloud_adapter.py`). model.log names the model that answered.
