#!/usr/bin/env python3
"""
ws.py - everyday web research from one CLI over Exa, Parallel, Firecrawl, context.dev, TinyFish, Brave, Tavily
and Keenable: search (web, news, code, papers, people, company, images, podcasts, law), vertical find (places,
shopping, flights, hotels, rich), fetch, answer, research, browser agent and page interact.

The engine lives in the wscore package next to this file (one module per provider). Every command has a
scenario-specific provider order (wscore.core.DEFAULT_CHAINS); the first available provider is tried and the
next one takes over on a missing key, an out-of-credits reply, an error, a bot wall or an empty result.
Out-of-credits providers are paused for a cooldown remembered in ../.state.json.

Standard library only. Keys come from ../.env (next to SKILL.md), falling back to process environment variables.

    python3 ws.py -h
    python3 ws.py <command> -h
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from wscore.commands import main  # noqa: E402

if __name__ == "__main__":
    main()
