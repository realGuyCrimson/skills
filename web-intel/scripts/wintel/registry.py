"""wintel.registry: per-op adapter tables for the professional ops, built from each i_<provider> module's CAPS / JOBS.

Adding a capability = add it to the provider module's CAPS dict (and a default chain in PRO_CHAINS below if the op
is new). The command layer reads OPS[op] and runs it through wscore.core.run_chain.
"""
from __future__ import annotations

from wscore.core import DEFAULT_CHAINS
from wscore.registry import load_modules

PRO_PROVIDERS = ("exa", "parallel", "firecrawl", "context", "tinyfish", "keenable", "monid")
MODULES = load_modules(__package__, "i", PRO_PROVIDERS)

# Default provider order per professional op (override in .env with WS_CHAIN_<OP>, e.g. WS_CHAIN_COMPANY=context,exa).
# monid is the free sft tier only (never the paid Monid providers).
PRO_CHAINS = {
    "extract":      ["firecrawl", "context", "tinyfish", "exa"],
    "parse":        ["firecrawl"],
    "brand":        ["context", "firecrawl"],
    "company":      ["context", "exa", "parallel", "firecrawl"],     # firecrawl = Alexandria, opt-in
    "people":        ["context", "exa", "firecrawl", "parallel", "monid"],  # search; firecrawl = Alexandria, opt-in
    "people_enrich": ["monid", "context", "exa", "firecrawl", "parallel"],  # enrich; firecrawl = Alexandria, opt-in
    "social":        ["monid"],
    "leads":        ["parallel", "exa", "tinyfish", "firecrawl"],
    "enrich":       ["parallel", "exa", "context", "tinyfish"],
    "enrich_batch": ["parallel", "exa"],
    "monitor":      ["firecrawl", "exa", "tinyfish", "context", "keenable"],  # monitors are per provider, not interchangeable
    "dataset":      ["tinyfish"],
    "scholar":      ["exa", "context", "firecrawl"],
    "scholar_read": ["firecrawl", "context"],
    "decide":       ["exa", "parallel"],
    "connector":    ["parallel", "firecrawl", "exa"],
    "versions":     ["keenable"],
}
for _op, _chain in PRO_CHAINS.items():
    DEFAULT_CHAINS.setdefault(_op, _chain)

import collections

OPS: dict = collections.defaultdict(dict)  # a missing op is an empty table, so the chain reports 'unsupported' instead of KeyError
for _p, _m in MODULES.items():
    for _op, _fn in getattr(_m, "CAPS", {}).items():
        OPS.setdefault(_op, {})[_p] = _fn
# people search and enrich share the adapters but not the chain order.
OPS.setdefault("people_enrich", {}).update(OPS.get("people", {}))

USAGE = {p: m.usage for p, m in MODULES.items() if callable(getattr(m, "usage", None))}  # usage() -> list[str]

JOBS: dict = {}
for _m in MODULES.values():
    JOBS.update(getattr(_m, "JOBS", {}))

__all__ = ["MODULES", "OPS", "USAGE", "JOBS", "PRO_CHAINS", "PRO_PROVIDERS"]
