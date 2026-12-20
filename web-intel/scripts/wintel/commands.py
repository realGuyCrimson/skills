"""wintel.commands: the professional `wi` command layer.

Each command group lives in its own module (cmd_*.py) exposing `register(sub, common)`; this file builds the parser
from them and adds the shared commands (job, status, usage, reset). A group module that fails to import is reported
on stderr and skipped, so one broken group cannot take the tool down.
"""
from __future__ import annotations

import argparse
import importlib
import json
import math
import re
import sys
import time

from wscore.core import (DEFAULT_CHAINS, JobPending, KEY_VARS, ProviderError, DryRun, _load_state, cfg, chain_for,
                         clear_exhausted, die, has_key, paused)

from wscore.registry import USAGE as CORE_USAGE

from .output import flush_notes, info
from .registry import JOBS, PRO_CHAINS, PRO_PROVIDERS, USAGE

CMD_MODULES = ["cmd_extract", "cmd_entities", "cmd_watch", "cmd_data", "cmd_social"]

_JOB_ID_RE = re.compile(r"[A-Za-z0-9_.:-]+")  # the id part of a job handle goes into a URL path


def _max_cost_arg(text: str) -> float:
    """--max-cost: a finite, non-negative number of USD (nan/inf/negatives would disable or break the cap)."""
    try:
        val = float(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"--max-cost must be a non-negative number, got {text!r}")
    if not math.isfinite(val) or val < 0:
        raise argparse.ArgumentTypeError(f"--max-cost must be a non-negative number, got {text!r}")
    return val


def cmd_job(a):
    kind, _, jid = a.handle.partition(":")
    if kind not in JOBS or not jid:
        die(f"unknown job handle {a.handle!r}; expected one of: {', '.join(k + ':<id>' for k in JOBS)}")
    if not _JOB_ID_RE.fullmatch(jid):
        die(f"invalid job id {jid!r} in handle {a.handle!r}: use letters, digits, _ . : -", 1)
    op, fin = JOBS[kind]
    t0 = time.time()
    try:
        res = fin(jid, a.max_wait)
    except JobPending as e:
        from .common import pending
        pending(e, a.json)
    except ProviderError as e:
        die(f"{a.handle}: {e.kind} - {e.msg}", 2)
    from .common import deliver
    deliver(op, a, kind.split("-")[0], res, [], time.time() - t0)


def cmd_usage(a):
    names = a.providers or (list(USAGE) + [p for p in CORE_USAGE if p not in USAGE])
    for p in names:
        fn = USAGE.get(p) or CORE_USAGE.get(p)
        if not fn:
            print(f"{p:<10} no usage endpoint")
            continue
        if not has_key(p):
            print(f"{p:<10} skipped (no {KEY_VARS[p]})")
            continue
        try:
            lines = fn() or ["(no usage data returned)"]
        except ProviderError as e:
            lines = [f"error: {e.kind} - {e.msg[:160]}"]
        for line in lines:
            print(f"{p:<10} {line}")


def cmd_status(a):
    st = _load_state().get("exhausted", {})
    print(f"{'provider':<10} {'key':<10} status")
    for p in PRO_PROVIDERS:
        key = cfg(KEY_VARS[p])
        notes = [f"{s} PAUSED until {rec['until']}" for s, rec in st.items()
                 if (s == p or s.startswith(p + ":")) and paused(s)]
        if not key:
            notes.append(f"skipped (set {KEY_VARS[p]})")
        print(f"{p:<10} {(key[:4] + '…') if key else '-':<10} {'; '.join(notes) or 'ready'}")
    print("\nprovider order per command:")
    for op in PRO_CHAINS:
        tag = " (overridden in .env)" if cfg("WS_CHAIN_" + op.upper()) else ""
        print(f"  {op:<13} {' > '.join(chain_for(op))}{tag}")


def cmd_reset(a):
    cleared = clear_exhausted(a.provider_name)
    print("cleared: " + (", ".join(cleared) if cleared else "nothing was paused"))


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-p", "--provider", help="put these providers first (comma list); the default chain follows")
    common.add_argument("--only", action="store_true", help="no fallback: use only --provider")
    common.add_argument("--json", action="store_true", help="wrap output in the machine-readable envelope")
    common.add_argument("--timeout", type=float, help="per-request timeout in seconds")
    common.add_argument("--out", metavar="FILE", help="write results to FILE (.json, .jsonl or .csv) instead of stdout")
    common.add_argument("--yes", action="store_true", help="confirm a spend the command estimates above $0.50")
    common.add_argument("--max-cost", dest="max_cost", type=_max_cost_arg, metavar="USD",
                        help="refuse to run if the estimate is higher")

    ap = argparse.ArgumentParser(prog="wi.py", description="Professional web data: extraction, enrichment, leads, monitoring.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="Run 'wi.py <command> -h' for command options. Orders and keys: 'wi.py status'.")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")
    for name in CMD_MODULES:
        try:
            importlib.import_module(f"{__package__}.{name}").register(sub, common)
        except Exception as e:  # noqa: BLE001
            info(f"warning: wintel.{name} failed to load ({type(e).__name__}: {e}); its commands are unavailable")

    j = sub.add_parser("job", parents=[common], help="check/finish an async job by handle (e.g. parallel-leads:<id>)")
    j.add_argument("handle")
    j.add_argument("--max-wait", type=float, default=300)
    j.set_defaults(fn=cmd_job)
    u = sub.add_parser("usage", help="account balances and usage per provider (live calls)")
    u.add_argument("providers", nargs="*")
    u.set_defaults(fn=cmd_usage)
    s = sub.add_parser("status", help="keys, paused providers, provider order")
    s.set_defaults(fn=cmd_status)
    r = sub.add_parser("reset", help="un-pause providers that were marked out of credits")
    r.add_argument("provider_name", nargs="?", default="all")
    r.set_defaults(fn=cmd_reset)
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        a.fn(a)
    except DryRun:
        flush_notes()
        sys.exit(0)
    except KeyboardInterrupt:
        die("interrupted", 130)
