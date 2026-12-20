"""wintel.common: run an op through its provider chain with uniform output and exit codes."""
from __future__ import annotations

import argparse
import json
import sys

from wscore.core import AllFailed, JobPending, NOTES, attempts_line, build_order, die, run_chain

from .output import flush_notes, info, write_output
from .registry import OPS


def deferred_common(common):
    """A copy of the shared flags with suppressed defaults.

    A command group whose leaves also accept the shared flags (`company`/`people`, `scholar`) needs this on every
    leaf: the group parser owns the real defaults, so repeating them on the leaf with SUPPRESS stops the leaf from
    resetting a value that was given before the action (`wi scholar -p exa search x`).
    """
    p = argparse.ArgumentParser(add_help=False)
    for act in common._actions:  # noqa: SLF001 - argparse has no public way to clone a parent parser
        if act.dest == argparse.SUPPRESS or not act.option_strings:
            continue
        if isinstance(act, argparse._StoreTrueAction):  # noqa: SLF001
            p.add_argument(*act.option_strings, dest=act.dest, action="store_true",
                           default=argparse.SUPPRESS, help=act.help)
        elif isinstance(act, argparse._StoreConstAction):  # noqa: SLF001
            p.add_argument(*act.option_strings, dest=act.dest, action="store_const", const=act.const,
                           default=argparse.SUPPRESS, help=act.help)
        else:
            p.add_argument(*act.option_strings, dest=act.dest, type=act.type, metavar=act.metavar,
                           default=argparse.SUPPRESS, help=act.help)
    return p


def run_op(op: str, a, call, *, label: str = "", adapters: dict | None = None, order: list | None = None):
    """Run `op` through its chain (WS_CHAIN_<OP> and -p/--only apply). `call(provider, fn)` invokes the adapter.
    Returns (provider, result, attempts, seconds). All providers failed -> exit 2; a job still running -> exit 3."""
    adapters = adapters if adapters is not None else OPS.get(op, {})
    if order is None:
        order = build_order(op, getattr(a, "provider", None), getattr(a, "only", False))
    try:
        return run_chain(op, order, adapters, call)
    except AllFailed as e:
        all_failed(op, e.attempts, getattr(a, "json", False))
    except JobPending as e:
        pending(e, getattr(a, "json", False))


def all_failed(op: str, attempts: list, as_json: bool = False) -> None:
    """Every provider failed: diagnostics go to stderr (stdout stays clean for pipes); --json prints the envelope."""
    if as_json:
        print(json.dumps({"op": op, "ok": False, "attempts": [{"provider": p, "kind": k, "message": m} for p, k, m in attempts]},
                         ensure_ascii=False, indent=1))
    else:
        info(f"# ALL PROVIDERS FAILED for {op}")
        for p, kind, msg in attempts:
            info(f"#   {p}: {kind} - {msg[:200]}")
        flush_notes()
    sys.exit(2)


def pending(e: JobPending, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps({"ok": False, "pending": True, "job": e.handle, "status": e.status}))
    else:
        info(f"# job still {e.status}: {e.handle}")
        info(f"# check again later with:  python3 wi.py job {e.handle}")
    sys.exit(3)


def header(op: str, provider: str, secs: float, attempts: list, extra: str = "") -> None:
    info(f"# {op} via {provider}{' · ' + extra if extra else ''} · {secs:.1f}s")
    if attempts:
        info(f"# tried first: {attempts_line(attempts)}")
    flush_notes()


def deliver(op: str, a, provider: str, data, attempts: list, secs: float, extra: str = "", fmt: str | None = None) -> None:
    """Print the header to stderr and the data to stdout or --out. With --json the data is wrapped in the standard
    {op, ok, provider, attempts, notes, data} envelope."""
    notes = list(dict.fromkeys(NOTES))
    header(op, provider, secs, attempts, extra)
    if getattr(a, "json", False):
        data = {"op": op, "ok": True, "provider": provider,
                "attempts": [{"provider": p, "kind": k, "message": m} for p, k, m in attempts],
                "notes": notes, "data": data}
    write_output(data, getattr(a, "out", None), fmt)
