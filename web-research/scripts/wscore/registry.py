"""wscore.registry: per-op adapter tables, built from each provider module's CAPS / JOBS / KEYLESS.

To add a capability, add it to the provider module's CAPS dict; nothing here needs editing for a new op name
(OPS is built from whatever the modules declare).
"""
from __future__ import annotations

import importlib

from .core import KEYLESS_REGISTRY, PROVIDERS

LOAD_ERRORS: dict = {}


def load_modules(package: str, prefix: str, providers) -> dict:
    """Import <package>.<prefix>_<provider> for each provider. A module that fails to import is reported on stderr and
    skipped, so one broken provider module cannot take the whole tool down."""
    import sys
    mods = {}
    for p in providers:
        try:
            mods[p] = importlib.import_module(f"{package}.{prefix}_{p}")
        except Exception as e:  # noqa: BLE001
            LOAD_ERRORS[f"{package}.{prefix}_{p}"] = f"{type(e).__name__}: {e}"
            print(f"warning: {package}.{prefix}_{p} failed to load ({type(e).__name__}: {e}); provider skipped", file=sys.stderr)
    return mods


MODULES = load_modules(__package__, "p", PROVIDERS)


def _table(attr: str) -> dict:
    """{op: {provider: adapter}} for CAPS or KEYLESS."""
    out: dict = {}
    for p, m in MODULES.items():
        for op, fn in getattr(m, attr, {}).items():
            out.setdefault(op, {})[p] = fn
    return out


OPS = _table("CAPS")          # OPS["search"]["exa"] -> exa_search
KEYLESS_OPS = _table("KEYLESS")
KEYLESS_REGISTRY.update(KEYLESS_OPS)
USAGE = {p: m.usage for p, m in MODULES.items() if callable(getattr(m, "usage", None))}  # usage() -> list[str] lines
SEARCH = OPS.get("search", {})
FETCH = OPS.get("fetch", {})
EXTRACT = OPS.get("extract", {})
RESEARCH = OPS.get("research", {})

# "exa-research" -> ("research", finish_exa_research)
JOBS: dict = {}
for _m in MODULES.values():
    JOBS.update(getattr(_m, "JOBS", {}))

# "exa-research" -> cancel(id) -> str
CANCEL: dict = {}
for _m in MODULES.values():
    CANCEL.update(getattr(_m, "CANCEL", {}))

__all__ = ["LOAD_ERRORS", "load_modules", "MODULES", "OPS", "KEYLESS_OPS", "USAGE", "SEARCH", "FETCH", "EXTRACT", "RESEARCH", "JOBS", "CANCEL"]
