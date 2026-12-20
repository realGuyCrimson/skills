#!/usr/bin/env python3
"""
wi.py - professional web data work over Exa, Parallel, Firecrawl, context.dev, TinyFish and Keenable:
structured extraction, company and people enrichment, lead lists, change monitoring, datasets, scholarly and
regulatory data.

Standalone: the engine is the wscore package next to this file (keys in ../.env, credit-pause state
in ../.state.json); the professional adapters live in the wintel package.

    python3 wi.py -h
    python3 wi.py <command> -h
"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from wintel.commands import main  # noqa: E402

if __name__ == "__main__":
    main()
