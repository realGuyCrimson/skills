"""wintel.cmd_watch: `wi monitor`, `wi dataset`, `wi versions` (change tracking and datasets)."""
from __future__ import annotations

from wscore.core import *  # noqa: F401,F403

from .common import all_failed, deliver, run_op  # noqa: F401
from .output import confirm_cost, info, read_rows, write_output  # noqa: F401
from .registry import OPS  # noqa: F401

ROW_COST = 0.10  # USD per complete TinySet row (dataset fill)


def _csv(value):
    """A comma-separated value as a list (adapters read include/exclude as lists)."""
    if value is None:
        return None
    return [x.strip() for x in str(value).split(",") if x.strip()] or None


def _columns(value):
    """--columns as a JSON array (inline or @file) or comma-separated names; None when absent."""
    if not value:
        return None
    raw = str(value).strip()
    if raw.startswith(("[", "{")) or raw.startswith("@"):
        data = load_json_arg(raw, "columns")
    else:
        data = [x.strip() for x in raw.split(",") if x.strip()]
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data:
        die("--columns: pass a JSON list like [{\"name\": \"url\", \"type\": \"url\"}] or comma-separated names")
    return data


def _prefixed(provider: str, data):
    """Copy a monitor record (or list of them) with the provider prefix on its id, so later actions can route."""
    def one(rec):
        if not isinstance(rec, dict):
            return rec
        mid = rec.get("id")
        if mid in (None, ""):
            return rec
        text = str(mid)
        if text.startswith(provider + ":"):
            return rec
        return {**rec, "id": f"{provider}:{text}"}
    return [one(x) for x in data] if isinstance(data, list) else one(data)


def _monitor_route(mid, a):
    """(provider, bare id) for get/delete/events/run: a prefixed id wins; a bare id needs exactly one -p provider."""
    raw = str(mid or "").strip()
    if not raw:
        die("monitor get/delete/events/run needs --id (the prefixed id from `wi monitor create` or `list`)")
    known = OPS.get("monitor", {})
    if ":" in raw:
        provider, _, bare = raw.partition(":")
        if provider not in known:
            die(f"--id {raw!r}: no monitor adapter for {provider!r}; choose one of: {', '.join(sorted(known))}")
        if not bare:
            die(f"--id {raw!r}: the part after {provider}: is empty")
        return provider, bare
    prefer = [p.strip().lower() for p in (getattr(a, "provider", None) or "").split(",") if p.strip()]
    if len(prefer) != 1:
        die(f"--id {raw!r} is a bare monitor id; monitors belong to one provider, so pass the prefixed id "
            f"(for example firecrawl:{raw}) from `wi monitor create`/`list`, or -p <provider>")
    if prefer[0] not in known:
        die(f"-p {prefer[0]}: no monitor adapter; choose one of: {', '.join(sorted(known))}")
    return prefer[0], raw


def _monitor_create_order(a) -> list:
    """Validate URL targets and keep whitespace-separated multi-URL targets on Exa only."""
    target = str(getattr(a, "target", None) or "").strip()
    order = build_order("monitor", a.provider, a.only)
    tokens = target.split()
    flags = [t.lower().startswith(("http://", "https://")) for t in tokens]
    if any(flags):
        if not all(flags):
            die("monitor create target mixes URLs and words; pass only whitespace-separated http(s) URLs "
                "for an Exa URL monitor, or a plain search query for a search monitor")
        if len(tokens) > 1:
            if "exa" not in order:
                die("monitor create: several whitespace-separated URLs are only supported by Exa, "
                    "but Exa is excluded from the provider order; use -p exa (and drop --only from other providers)")
            why = unavailable_reason("exa", "monitor")
            if why:
                die(f"monitor create: several whitespace-separated URLs need Exa, but Exa is unavailable "
                    f"({why[1]})")
            return ["exa"]
    return order


def cmd_monitor(a):
    action = (a.action or "").lower()
    if getattr(a, "live", False):
        if getattr(a, "schedule", None):
            die("monitor: pass either --schedule or --live, not both")
        a.schedule = "live"
    if action == "create" and not str(getattr(a, "target", None) or "").strip():
        die("monitor create needs --target (a URL or a search query)")

    if action in ("create", "list"):
        order = _monitor_create_order(a) if action == "create" else None
        p, res, attempts, secs = run_op("monitor", a, lambda _, fn: fn(action, a), order=order)
        res = _prefixed(p, res)
        if action == "create" and isinstance(res, dict) and res.get("id"):
            NOTES.append(f"monitor id {res['id']} is provider-scoped; use it as-is with get/delete/events/run")
        deliver(f"monitor {action}", a, p, res, attempts, secs)
        return

    provider, bare = _monitor_route(getattr(a, "id", None), a)
    a.id = bare
    adapters = {provider: OPS["monitor"][provider]}
    try:
        p, res, attempts, secs = run_chain("monitor", [provider], adapters, lambda _, fn: fn(action, a))
    except AllFailed as e:
        all_failed(f"monitor {action}", e.attempts, getattr(a, "json", False))
    if action == "events":
        seen = res  # event/check ids are not monitor ids
    else:
        seen = _prefixed(p, res)
    deliver(f"monitor {action}", a, p, seen, attempts, secs, extra=f"{p}:{bare}")


def cmd_dataset(a):
    action = (a.action or "").lower()
    if action == "create":
        if not str(getattr(a, "query", None) or "").strip():
            die("dataset create needs --query (what the dataset is about)")
        columns = _columns(getattr(a, "columns", None))
        if not columns:
            die("dataset create needs --columns (JSON [{name,type,...}] or comma-separated names)")
        a.columns = columns
        populate = getattr(a, "populate", True)
        if populate and getattr(a, "num", None) is None:
            die("dataset create: --num N is required because rows bill $0.10 each; "
                "pass --no-populate to create an empty dataset")
        if populate and getattr(a, "num", None) is not None:
            confirm_cost(round(int(a.num) * ROW_COST, 2), a, f"dataset create ({a.num} rows at ${ROW_COST:.2f})")
    elif action in ("get", "rows", "delete") and not str(getattr(a, "id", None) or "").strip():
        die(f"dataset {action} needs --id (from `wi dataset create` or `wi dataset list`)")

    p, res, attempts, secs = run_op("dataset", a, lambda _, fn: fn(action, a))
    deliver(f"dataset {action}", a, p, res, attempts, secs)


def cmd_versions(a):
    p, res, attempts, secs = run_op("versions", a, lambda _, fn: fn(a))
    extra = f"as of {a.as_of}" if getattr(a, "as_of", None) else a.url
    deliver("versions", a, p, res, attempts, secs, extra=extra)


def register(sub, common):
    """Add this group's subparsers to `sub` (each with parents=[common] and set_defaults(fn=...))."""
    m = sub.add_parser("monitor", parents=[common],
                       help="change monitoring: create/list/get/delete/events/run (ids are provider-scoped)")
    m.add_argument("action", choices=["create", "list", "get", "delete", "events", "run"])
    m.add_argument("--target", help="what to watch: a page URL, whitespace-separated URLs (Exa URL monitors: "
                                    "up to 100), or a search query")
    m.add_argument("--schedule", help="when to check: cron, 'hourly', 'daily' or 'every 6 hours'")
    m.add_argument("--timezone", help="time zone for a cron schedule (default UTC)")
    m.add_argument("--goal", help="what counts as a change, in words (Exa URL monitors: instructions, up to 4096 chars)")
    m.add_argument("--judge", action=argparse.BooleanOptionalAction, default=None,
                   help="judge whether changed pages are meaningful (--no-judge to disable)")
    m.add_argument("--webhook", metavar="URL",
                   help="deliver events to this webhook (required for Exa URL monitors; public HTTPS)")
    m.add_argument("--email", help="email recipients for change notices, comma-separated")
    m.add_argument("--min-importance", dest="min_importance", choices=["regular", "notable", "major"],
                   help="lowest importance to deliver")
    m.add_argument("--max-results", dest="max_results", type=int, help="most results per check")
    m.add_argument("--snippet-max-length", dest="snippet_max_length", type=int,
                   help="snippet characters per delivered result")
    m.add_argument("--dedupe", action=argparse.BooleanOptionalAction, default=None,
                   help="drop repeats across deliveries (--no-dedupe to keep them)")
    m.add_argument("--moderation", choices=["moderate", "strict"], help="content moderation level")
    m.add_argument("--exclude", type=_csv, help="domains to exclude, comma-separated")
    m.add_argument("--include", type=_csv, help="domains to include only, comma-separated")
    m.add_argument("--retention-days", dest="retention_days", type=int, help="days to keep check history")
    m.add_argument("--crawl-limit", dest="crawl_limit", type=int, help="pages to crawl per check")
    m.add_argument("--search-window", dest="search_window", help="how far back a search check looks (e.g. 24h)")
    m.add_argument("--id", help="monitor id from create/list (provider:id), or a bare id with -p")
    m.add_argument("--status", help="only monitors in this status")
    m.add_argument("--since", help="events created since this date (or delivery id where supported)")
    m.add_argument("--after", help="events after this cursor/delivery id")
    m.add_argument("--limit", type=int, help="most monitors/events to return")
    m.add_argument("--offset", type=int, help="monitors to skip (list)")
    m.add_argument("--cursor", help="next cursor from a previous listing")
    m.add_argument("--live", action="store_true", help="watch continuously (Keenable: schedule=live)")
    m.set_defaults(fn=cmd_monitor)

    d = sub.add_parser("dataset", parents=[common], help="provider datasets: create/list/get/rows/delete (TinySet)")
    d.add_argument("action", choices=["create", "list", "get", "rows", "delete"])
    d.add_argument("--query", help="what the dataset is about (create)")
    d.add_argument("--columns", help="columns as JSON [{name,type,...}] or comma-separated names (create)")
    d.add_argument("--num", type=int, help="rows to fill (create; $0.10 each, required unless --no-populate)")
    d.add_argument("--no-populate", dest="populate", action="store_false",
                   help="create the dataset without filling any rows")
    d.add_argument("--id", help="dataset id (get/rows/delete)")
    d.add_argument("--limit", type=int, help="most rows to return")
    d.add_argument("--after", help="row cursor from a previous rows call")
    d.set_defaults(fn=cmd_dataset)

    v = sub.add_parser("versions", parents=[common],
                       help="page history: capture times, or the page text as of a date (Keenable Time Machine)")
    v.add_argument("url")
    v.add_argument("--as-of", dest="as_of", help="read the page as it stood at this time (YYYY-MM-DD or ISO 8601)")
    v.add_argument("--max-chars", dest="max_chars", type=int, help="text characters with --as-of (0 = full page)")
    v.add_argument("--from", dest="from_", metavar="DATE", help="earliest capture to list")
    v.add_argument("--to", dest="to", metavar="DATE", help="latest capture to list")
    v.add_argument("--collapse", choices=["none", "hour", "day", "week", "month", "year"],
                   help="merge captures per period")
    v.add_argument("--limit", type=int, help="most captures to return (1-1000)")
    v.add_argument("--cursor", help="next cursor from a previous listing")
    v.set_defaults(fn=cmd_versions)
