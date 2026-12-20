"""wintel.i_exa: Exa adapters for the professional `wi` commands (extraction, enrichment, leads, monitoring...).

CAPS maps a pro op name to its adapter; wintel/registry.py builds the tables. See reference/ARCHITECTURE.md.

Ops
---
decide         POST /search with `decisions` (typed answers) and/or `outputSchema`; one request, no extra charge.
monitor        POST/GET/DELETE /monitors, POST /monitors/{id}/trigger, GET /monitors/{id}/runs[/{runId}].
               Two monitor types: search (a.target is a search query -> `search` object) and URL (a.target is one
               or whitespace-separated HTTP(S) URLs, 1-100 unique, <=2048 chars each -> type "url" with `urls`,
               `instructions` from a.goal <=4096 chars, `outputSchema` from a.schema, interval trigger from
               a.schedule). Exa's OpenAPI requires a webhook on create for both types; for URL monitors a missing
               a.webhook raises unsupported naming --webhook rather than silently creating a search monitor.
               Search monitors keep the existing behavior (optional webhook, goal stored in metadata only).
               Limits (from the Exa docs/spec): interval only, minimum 1h, no cron; search accepts only query /
               numResults / includeDomains / excludeDomains / contents; at most 10 new search pages per run;
               webhookSecret is returned once at creation and verifies Exa-Signature; runs never overlap.
               `list` sends type=all so both monitor types are returned. `events` reads runs; for URL runs each
               result entry reports hasChange and, when changed, content and the unified text diff (first 25 entries
               per run come from the list endpoint; any hasMore pages are fetched via GET /runs/{runId}).
               Practical local pattern: create -> run -> events (poll; output is null until a run completes).
enrich         one Exa Agent run per call, `input.data` holds the row, `outputSchema` is built from `columns`.
enrich_batch   one Exa Agent run for many rows (outputSchema root `rows`); same finisher as enrich.
company        /search category "company" (typed `results[].entities[]`) and enrich by domain or name.
people         /search category "people"; date filters and excludeDomains are rejected by Exa and are dropped.
extract        /contents with `summary.schema` (or `summary.query`) plus optional `subpages`/`subpageTarget`.
scholar        /search category "publication" (350M-paper corpus) with normalized publication keys.
leads          one Exa Agent run that fills a table from `columns`, honouring a.max_cost and a.exclude.

Cost: Agent ops (enrich, enrich_batch, leads) default to effort "low" ($0.025 fixed) so no run exceeds the 5-cent
cost-safety rule; pass a.effort (or a.max_cost, which sets budget.maxCostDollars) to raise quality. `ultra` is
refused unless a budget is given, because its default cap is $20. `extract` costs $1/1k pages; searches bill at
their search-type price (auto $7/1k). EXA_BASE_URL (or WS_EU=1) selects the EU endpoint, as elsewhere in the engine.
"""
from __future__ import annotations

from wscore.core import *  # noqa: F401,F403


EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "auto", "ultra")

# Fixed per-run price of each non-metered effort, from the Exa pricing page.
EFFORT_PRICE = {"minimal": 0.012, "low": 0.025, "medium": 0.10, "high": 0.50, "xhigh": 1.00}

TERMINAL = ("completed", "failed", "cancelled")

PERIOD_WORDS = {"hourly": "1h", "every hour": "1h", "daily": "1d", "every day": "1d",
                "weekly": "7d", "every week": "7d"}

# The common five-field cron expressions; Exa itself only takes an interval. A cron that runs more
# often than the 1h minimum ("* * * * *") is deliberately absent so it is refused, not relaxed.
CRON_PERIODS = {"0 * * * *": "1h", "@hourly": "1h", "@daily": "1d", "@weekly": "7d",
                "0 */6 * * *": "6h", "0 */12 * * *": "12h", "0 0 * * *": "1d",
                "0 0 * * 0": "7d", "0 0 * * 1": "7d"}

TYPE_MAP = {"string": "string", "text": "string", "str": "string", "date": "string", "url": "string",
            "email": "string", "number": "number", "float": "number", "integer": "integer", "int": "integer",
            "boolean": "boolean", "bool": "boolean", "array": "array", "list": "array"}


def _base():
    b = cfg("EXA_BASE_URL")
    if b:
        return b.rstrip("/")
    eu = cfg("WS_EU", "").strip().lower()
    return "https://api.eu.exa.ai" if eu in ("1", "true", "yes", "on") else EXA


_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")


def _path_id(v, what):
    """Validate and quote an id that goes into a URL path (contract rule 7)."""
    sid = str(v or "")
    if not _ID_RE.fullmatch(sid):
        raise ProviderError("unsupported", f"{what} id {v!r} contains characters that are not allowed in a URL path")
    return urllib.parse.quote(sid, safe="")


def _num(a, default=10):
    try:
        n = int(getattr(a, "num", None) or default)
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, 100))


def _limit(a, names, default, cap):
    """Page size from the first of `names` that is set: the monitor commands define --limit and --max-results,
    never --num, so adapters must read the flag the command really has."""
    for name in names:
        v = getattr(a, name, None)
        if v not in (None, ""):
            try:
                return max(1, min(int(v), cap))
            except (TypeError, ValueError):
                continue
    return default


def _timeout(a, default):
    t = getattr(a, "timeout", None)
    return float(t) if t else default


def _max_wait(a):
    v = getattr(a, "max_wait", None)
    return 300.0 if v is None or v == "" else float(v)


def _target(a, default=10):
    try:
        n = int(getattr(a, "num", None) or default)
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, 1000))


def _obj_arg(v, name):
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except json.JSONDecodeError:
            raise ProviderError("unsupported", f"{name} must be a JSON object")
    if v and not isinstance(v, dict):
        raise ProviderError("unsupported", f"{name} must be a JSON object")
    return v or {}


def _text_list(v):
    if not v:
        return []
    if isinstance(v, dict):
        return [str(x).strip() for x in v if str(x).strip()]
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def _domain_list(v):
    if not v:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return domains(str(v))


def _citations(r, limit=5):
    return [{"title": x.get("title") or "", "url": x.get("url") or ""}
            for x in (r.get("results") or [])[:limit] if x.get("url")]


def _warnings(r):
    for w in r.get("warnings") or []:
        if isinstance(w, dict):
            path = f" {w['path']}" if w.get("path") else ""
            NOTES.append(f"exa warning {w.get('code') or ''}{path}: {w.get('message') or ''}".strip())
    for n in r.get("notices") or []:
        if isinstance(n, dict):
            NOTES.append(f"exa notice: {n.get('message') or n.get('code') or ''}".strip())
        elif n:
            NOTES.append(f"exa notice: {n}")


def _parse_date(v):
    try:
        return parse_when(str(v))
    except SystemExit:
        raise ProviderError("unsupported",
                            f"can't parse date {v!r}; use 24h / 7d / 2w / 3m / 1y or YYYY-MM-DD")


def _bound(v):
    """An aware datetime, '7d', or an ISO date -> Exa's ISO-Z string ('' when absent)."""
    if not v:
        return ""
    if hasattr(v, "strftime"):
        return iso_z(v)
    d = _parse_date(v)
    return iso_z(d) if d else ""


def _when(v):
    if not v:
        return None
    if hasattr(v, "isoformat"):
        return v
    return _parse_date(v)


def _ts(s):
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- decide


def _criteria(options):
    if isinstance(options, dict):
        return {str(k): str(v) for k, v in options.items()}
    return {str(o): f"Use this option when the answer is {o}." for o in options}


def exa_decide(a):
    q = (getattr(a, "question", None) or getattr(a, "query", None) or "").strip()
    if not q:
        raise ProviderError("unsupported", "decide needs a question")
    options = getattr(a, "options", None)
    if isinstance(options, str):
        options = _text_list(options)
    schema = getattr(a, "schema", None)
    if not options and not schema:
        raise ProviderError("unsupported", "decide needs a.options (2 or more) or a.schema")
    if options and len(options) < 2:
        raise ProviderError("unsupported", "Exa choice questions need 2 to 255 options")

    body = {"query": q, "type": "auto", "numResults": _num(a)}
    decisions = {"questions": {}}
    prompt = getattr(a, "decision_prompt", None) or getattr(a, "prompt", None)
    if prompt:
        decisions["decisionPrompt"] = str(prompt)[:5000]
    if options:
        decisions["questions"]["decision"] = {"type": "choice", "instructions": q[:2000],
                                              "criteria": _criteria(options)}
    if schema:
        body["outputSchema"] = schema
        decisions["questions"]["answerable"] = {
            "type": "noul", "instructions": f"Is the requested answer supported by the results? {q}"[:2000]}
    body["decisions"] = decisions

    r = api("exa", "POST", f"{_base()}/search", body=body, timeout=_timeout(a, 60))
    _warnings(r)
    NOTES.append("exa: decision answers carry no citations of their own; citations are the top results used")
    answers = (r.get("decisions") or {}).get("answers") or {}
    if not answers:
        raise ProviderError("empty", "Exa returned no decision answers")
    out = {"citations": _citations(r), "mode": "search/decisions" + ("+outputSchema" if schema else "")}
    ans = answers.get("decision") or next(iter(answers.values()))
    kind = ans.get("type")
    if kind == "choice":
        out["decision"] = ans.get("choice")
        out["probabilities"] = ans.get("probabilities") or {}
        if ans.get("confidence") is not None:
            out["confidence"] = ans.get("confidence")
    elif kind == "noul":
        out["probabilities"] = {"answerable": ans.get("noul")}
        out["decision"] = bool((ans.get("noul") or 0) >= 0.5)
    elif kind in ("refusal", "unknown"):
        NOTES.append("exa: the question could not be answered from the results")
        out["decision"] = None
    else:
        out["decision"] = ans.get("choice") or ans.get("score") or ans.get("noul")
        NOTES.append(f"exa: unrecognised decision answer type {kind!r}")
    if schema:
        content = (r.get("output") or {}).get("content")
        if content is not None:
            if options:
                out["structured"] = content
            else:
                out["decision"] = content
        elif not options:
            raise ProviderError("empty", "Exa returned no structured decision")
    return out


# ---------------------------------------------------------------- monitor


def _period(s):
    t = " ".join(str(s or "").lower().split())
    if not t:
        return None
    if t in PERIOD_WORDS:
        return PERIOD_WORDS[t]
    if t in CRON_PERIODS:
        p = CRON_PERIODS[t]
        NOTES.append(f"exa: cron {s!r} mapped to the interval {p}; runs are anchored to the monitor's "
                     "creation time, not to the cron's calendar time")
        return p
    if len(t.split()) == 5:
        raise ProviderError("unsupported", f"Exa monitors take an interval (1h, 6h, 1d, 7d), not cron {s!r}")
    m = re.match(r"^(?:every\s+)?(\d+)\s*(h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|weeks)$", t)
    if not m:
        raise ProviderError("unsupported", f"can't map schedule {s!r} to an Exa interval (1h, 6h, 1d, 7d)")
    n, u = int(m.group(1)), m.group(2)
    hours = n * 24 * 7 if u.startswith("w") else (n * 24 if u.startswith("d") else n)
    if hours < 1:
        raise ProviderError("unsupported", "Exa monitors have a 1-hour minimum interval")
    if hours % 24 == 0:
        return f"{hours // 24}d"
    return f"{hours}h"


def _webhook_url(url):
    u = str(url or "").strip()
    if not u.lower().startswith("https://"):
        raise ProviderError("unsupported", "Exa --webhook needs a public HTTPS URL")
    try:
        host = (urllib.parse.urlsplit(u).hostname or "").lower()
    except ValueError:
        raise ProviderError("unsupported", f"Exa --webhook is not a valid URL: {u!r}") from None
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local") or host == "example.com" \
            or host.endswith(".example.com"):
        raise ProviderError("unsupported", f"Exa rejects {host or 'this host'} as a --webhook destination")
    return u


def _target_urls(target):
    """Whitespace-separated HTTP(S) URLs as a URL-monitor target, or None for a search query.
    A target that mixes URLs and other words is refused rather than silently treated as a search."""
    tokens = target.split()
    flags = [t.lower().startswith(("http://", "https://")) for t in tokens]
    if not any(flags):
        return None
    if not all(flags):
        raise ProviderError("unsupported",
                            "monitor target mixes URLs and search text; pass only whitespace-separated http(s) "
                            "URLs for a URL monitor, or a plain search query for a search monitor")
    urls, seen = [], set()
    for u in tokens:
        if len(u) > 2048:
            raise ProviderError("unsupported", "Exa URL monitor URLs must be at most 2048 characters each")
        try:
            parts = urllib.parse.urlsplit(u)
        except ValueError:
            raise ProviderError("unsupported", f"not a valid http(s) URL for a URL monitor: {u!r}") from None
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            raise ProviderError("unsupported", f"not a valid http(s) URL for a URL monitor: {u!r}")
        if u not in seen:
            seen.add(u)
            urls.append(u)
    if len(urls) > 100:
        raise ProviderError("unsupported", f"Exa URL monitors accept at most 100 URLs (got {len(urls)})")
    if len(urls) < len(tokens):
        NOTES.append(f"exa: removed {len(tokens) - len(urls)} duplicate URL(s); Exa requires unique URLs")
    return urls


def _monitor_brief(m):
    m = m if isinstance(m, dict) else {}
    kind = m.get("type") or ("url" if ("urls" in m or "url" in m) else "search")
    if kind == "url":
        urls = m.get("urls")
        if isinstance(urls, list):
            target = list(urls)
        elif isinstance(urls, str) and urls:
            target = [urls]
        elif m.get("url"):
            target = [m["url"]]
        else:
            target = []
    else:
        target = (m.get("search") or {}).get("query")
    out = {"id": m.get("id"), "type": kind, "status": m.get("status"), "target": target,
           "schedule": ((m.get("trigger") or {}).get("period") or "manual"), "events": []}
    if m.get("name"):
        out["name"] = m.get("name")
    if m.get("nextRunAt"):
        out["next_run"] = m.get("nextRunAt")
    return out


def _url_run_results(results):
    rows = []
    for x in results or []:
        if not isinstance(x, dict):
            continue
        row = {"url": x.get("url"), "hasChange": bool(x.get("hasChange"))}
        for key in ("content", "diff", "error", "statusCode", "fetchedAt", "previousFetchedAt"):
            if x.get(key) is not None:
                row[key] = x.get(key)
        rows.append(row)
    return rows


def _run_brief(run):
    out = run.get("output")
    out = out if isinstance(out, dict) else {}
    raw = out.get("results") or []
    kind = run.get("type") or ("url" if any(isinstance(x, dict) and "hasChange" in x for x in raw) else "search")
    brief = {"id": run.get("id"), "type": kind, "status": run.get("status"),
             "created_at": run.get("createdAt"), "completed_at": run.get("completedAt"),
             "fail_reason": run.get("failReason")}
    if kind == "url":
        brief["results"] = _url_run_results(raw)
        brief["has_more"] = bool(out.get("hasMore"))
        brief["next_cursor"] = out.get("nextCursor")
    else:
        brief["results"] = raw
        brief["content"] = out.get("content")
    return brief


def _monitor_create_url(a, target, urls):
    webhook = getattr(a, "webhook", None)
    if not webhook:
        raise ProviderError("unsupported",
                            "Exa URL monitors require a webhook (the API requires webhook on create); "
                            "pass --webhook URL with a public HTTPS endpoint")
    body = {"type": "url", "urls": urls,
            "name": str(getattr(a, "name", None) or (urls[0] if len(urls) == 1 else target))[:250]}
    goal = getattr(a, "goal", None)
    if goal:
        text = str(goal)
        if len(text) > 4096:
            text = text[:4096]
            NOTES.append("exa: URL monitor instructions truncated to 4096 characters")
        body["instructions"] = text
    else:
        NOTES.append("no --goal: Exa URL monitors report any text change on the watched pages")
    period = _period(getattr(a, "schedule", None))
    if period:
        body["trigger"] = {"type": "interval", "period": period}
    else:
        NOTES.append("manual-only monitor: no schedule given, run it with `monitor run`")
    body["webhook"] = {"url": _webhook_url(webhook), "events": ["monitor.run.completed"]}
    if getattr(a, "schema", None):
        body["outputSchema"] = a.schema
    r = api("exa", "POST", f"{_base()}/monitors", body=body, timeout=_timeout(a, 60))
    NOTES.append("exa monitors bill per run ($2/1k requests + $1/1k pages, $1/1k results above 10); the first "
                 "successful check of each URL records its baseline and reports no changes")
    out = _monitor_brief(r)
    if r.get("webhookSecret"):
        out["webhook_secret"] = r["webhookSecret"]
        NOTES.append("webhookSecret is shown once: store it to verify the Exa-Signature header")
    return out


def _monitor_create(a):
    target = (getattr(a, "target", None) or getattr(a, "query", None) or "").strip()
    if not target:
        raise ProviderError("unsupported", "monitor create needs a.target (a URL or a search query)")
    urls = _target_urls(target)
    if urls is not None:
        return _monitor_create_url(a, target, urls)
    search = {"query": target, "contents": {"highlights": True}}
    n = getattr(a, "max_results", None) or getattr(a, "num", None)
    if n:
        search["numResults"] = _limit(a, ("max_results", "num"), 10, 100)
    if getattr(a, "include", None):
        search["includeDomains"] = _domain_list(a.include)
    if getattr(a, "exclude", None):
        search["excludeDomains"] = _domain_list(a.exclude)
    body = {"name": (getattr(a, "name", None) or target)[:250], "search": search}
    period = _period(getattr(a, "schedule", None))
    if period:
        body["trigger"] = {"type": "interval", "period": period}
    else:
        NOTES.append("manual-only monitor: no schedule given, run it with `monitor run`")
    if getattr(a, "webhook", None):
        body["webhook"] = {"url": _webhook_url(a.webhook), "events": ["monitor.run.completed"]}
    else:
        NOTES.append("no webhook: Exa delivers runs only by webhook; poll `monitor events` after `monitor run`")
    if getattr(a, "schema", None):
        body["outputSchema"] = a.schema
    goal = getattr(a, "goal", None)
    if goal:
        body["metadata"] = {"goal": str(goal)[:250]}
        NOTES.append("Exa monitors use a fixed relevance/novelty check; the goal is stored in metadata only")
    r = api("exa", "POST", f"{_base()}/monitors", body=body, timeout=_timeout(a, 60))
    out = _monitor_brief(r)
    if r.get("webhookSecret"):
        out["webhook_secret"] = r["webhookSecret"]
        NOTES.append("webhookSecret is shown once: store it to verify the Exa-Signature header")
    return out


def _full_url_run(base, qid, run, timeout):
    """Fetch the remaining URL results of a run from GET /monitors/{id}/runs/{runId} when the list page says hasMore."""
    out = run.get("output")
    out = out if isinstance(out, dict) else {}
    raw = out.get("results") or []
    kind = run.get("type") or ("url" if any(isinstance(x, dict) and "hasChange" in x for x in raw) else "search")
    if kind != "url" or not (out.get("hasMore") and out.get("nextCursor")):
        return run
    rid = run.get("id")
    if not rid:
        return run
    raw_rid = _path_id(rid, "monitor run")
    results = list(raw)
    has_more, cursor, pages = True, out.get("nextCursor"), 0
    seen, repeated = set(), False
    while has_more and cursor and pages < 20:
        if cursor in seen:
            repeated = True
            break
        seen.add(cursor)
        page = api("exa", "GET", f"{base}/{qid}/runs/{raw_rid}",
                   params={"cursor": cursor, "limit": 100}, timeout=timeout)
        pout = page.get("output")
        pout = pout if isinstance(pout, dict) else {}
        results.extend(pout.get("results") or [])
        has_more = bool(pout.get("hasMore"))
        cursor = pout.get("nextCursor")
        pages += 1
    if repeated:
        NOTES.append(f"monitor events: run {rid} returned a repeated cursor; stopped paginating")
        has_more, cursor = False, None
    elif has_more:
        NOTES.append(f"monitor events: run {rid} still has more URL results after {pages} pages")
    new_out = dict(out)
    new_out["results"] = results
    new_out["hasMore"] = has_more
    new_out["nextCursor"] = cursor
    return {**run, "output": new_out}


def exa_monitor(action, a):
    act = (action or "").lower()
    act = {"runs": "events", "trigger": "run"}.get(act, act)
    base = f"{_base()}/monitors"
    mid = getattr(a, "id", None) or getattr(a, "monitor_id", None)
    if act == "create":
        return _monitor_create(a)
    if act == "list":
        params = {"type": "all", "limit": _limit(a, ("limit", "num"), 50, 100),
                  "cursor": getattr(a, "cursor", None), "name": getattr(a, "name", None)}
        r = api("exa", "GET", base, params=params, timeout=_timeout(a, 60))
        return [_monitor_brief(m) for m in r.get("data") or []]
    if not mid:
        raise ProviderError("unsupported", f"monitor {act or 'action'} needs a monitor id (a.id)")
    raw_id = str(mid)
    qid = _path_id(raw_id, f"monitor {act}")
    if act == "get":
        return _monitor_brief(api("exa", "GET", f"{base}/{qid}", timeout=_timeout(a, 60)))
    if act == "delete":
        r = api("exa", "DELETE", f"{base}/{qid}", timeout=_timeout(a, 60))
        out = _monitor_brief(r)
        out["id"] = out.get("id") or raw_id
        out["status"] = out.get("status") or "deleted"
        return out
    if act == "run":
        r = api("exa", "POST", f"{base}/{qid}/trigger", timeout=_timeout(a, 60))
        return {"id": raw_id, "status": "triggered" if r.get("triggered") else "not triggered",
                "target": None, "schedule": None, "events": []}
    if act == "events":
        params = {"limit": _limit(a, ("limit", "num"), 20, 100), "cursor": getattr(a, "cursor", None)}
        since = _when(getattr(a, "since", None))
        r = api("exa", "GET", f"{base}/{qid}/runs", params=params, timeout=_timeout(a, 60))
        runs = r.get("data") or []
        if since:
            runs = [x for x in runs if (_ts(x.get("createdAt")) or since) >= since]
            NOTES.append(f"monitor events: runs created since {since.isoformat(timespec='minutes')} (filtered locally)")
        timeout = _timeout(a, 60)
        runs = [_full_url_run(base, qid, x, timeout) for x in runs]
        return {"id": raw_id, "status": None, "target": None, "schedule": None,
                "events": [_run_brief(x) for x in runs]}
    raise ProviderError("unsupported", f"unknown monitor action {action!r} (create, list, get, delete, events, run)")


# ---------------------------------------------------------------- agent runs (enrich, leads)


def _effort(a, default="low"):
    e = str(getattr(a, "effort", None) or default).strip().lower()
    if e not in EFFORTS:
        raise ProviderError("unsupported", f"Exa agent effort must be one of {', '.join(EFFORTS)}")
    return e


def _budget(a, effort):
    b = {}
    raw = getattr(a, "max_cost", None)
    if raw not in (None, ""):
        try:
            v = float(raw)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", "max_cost must be a number of US dollars")
        if not (v > 0):
            raise ProviderError("unsupported", "max_cost must be above $0; every Exa agent run costs at least "
                                f"${EFFORT_PRICE['minimal']:.3f}")
        if effort in ("auto", "ultra"):
            if v < 1:
                raise ProviderError("unsupported", f"max_cost ${v:.2f} is below Exa's $1 minimum agent budget; "
                                    "raise it to at least $1")
            b["maxCostDollars"] = min(v, 100.0)
        else:
            price = EFFORT_PRICE[effort]
            if v < price:
                raise ProviderError("unsupported", f"max_cost ${v:.2f} is below the ${price:.2f} fixed price "
                                    f"of effort {effort}")
            if v >= 1:
                b["maxCostDollars"] = min(v, 100.0)
                NOTES.append("exa: for a fixed effort, max_cost only caps contact-enrichment calls; "
                             "use effort auto to cap the whole run")
            else:
                NOTES.append(f"exa: max_cost ${v:.2f} is below the $1 budget minimum; the ${price:.2f} fixed "
                             "run price fits, but extra contact-enrichment calls cannot be capped")
    secs = getattr(a, "max_seconds", None) or getattr(a, "max_duration", None)
    if secs:
        try:
            secs = int(secs)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", "max_seconds must be a number of seconds")
        if effort == "ultra":
            b["maxDurationSeconds"] = max(300, min(secs, 10800))
        else:
            NOTES.append("exa: max_seconds applies only to effort=ultra; ignored")
    if effort == "ultra" and "maxCostDollars" not in b:
        raise ProviderError("unsupported", "Exa agent ultra has a $20 default cap; pass max_cost to allow it")
    return b


def _cost_note(st):
    c = (st.get("costDollars") or {}).get("total")
    if isinstance(c, (int, float)) and c > 0:
        NOTES.append(f"exa agent run cost about ${c:.4f}")
    acu = (st.get("usage") or {}).get("agentComputeUnits")
    if isinstance(acu, (int, float)) and acu > 0:
        NOTES.append(f"exa agent run used {acu:g} ACUs")


def _fail(st):
    err = st.get("error") or {}
    raise ProviderError("http", f"run {st.get('status')}: {err.get('message') or st.get('stopReason') or 'failed'}")


def _finish_run(first, rid, a, prefix):
    url_id = _path_id(rid, prefix)
    if first.get("status") in TERMINAL:
        if first.get("status") != "completed":
            _fail(first)
        _cost_note(first)
        return first
    st = poll(lambda: api("exa", "GET", f"{_base()}/agent/runs/{url_id}", timeout=60),
              lambda s: s.get("status") in TERMINAL, _max_wait(a), 6,
              f"{prefix}:{rid}")
    if st.get("status") != "completed":
        _fail(st)
    _cost_note(st)
    return st


def _start_run(body, a):
    r = api("exa", "POST", f"{_base()}/agent/runs", body=body, timeout=_timeout(a, 60))
    rid = r.get("id")
    if not rid:
        raise ProviderError("http", f"could not start an agent run: {str(r)[:200]}")
    return r, rid


def _structured(out):
    s = out.get("structured")
    if s is None:
        t = (out.get("text") or "").strip()
        if t:
            try:
                s = json.loads(t)
            except json.JSONDecodeError:
                s = None
    return s


def _cols(columns):
    if isinstance(columns, str):
        try:
            columns = json.loads(columns)
        except json.JSONDecodeError:
            columns = _text_list(columns)
    out = []
    for c in columns or []:
        if isinstance(c, str) and c.strip():
            out.append({"name": c.strip(), "description": "", "type": "string"})
        elif isinstance(c, dict) and (c.get("name") or c.get("column")):
            out.append({"name": str(c.get("name") or c.get("column")),
                        "description": str(c.get("description") or ""),
                        "type": str(c.get("type") or "string")})
    return out


def _prop(c):
    t = TYPE_MAP.get(str(c.get("type") or "string").lower(), "string")
    p = {"type": t}
    if t == "array":
        p["items"] = {"type": "string"}
    if c.get("description"):
        p["description"] = c["description"]
    return p


def _row_schema(cols):
    return {"type": "object", "properties": {c["name"]: _prop(c) for c in cols},
            "required": [c["name"] for c in cols]}


def _batch_schema(cols):
    return {"type": "object", "properties": {"rows": {"type": "array", "items": _row_schema(cols)}},
            "required": ["rows"]}


def _fields_text(cols):
    return "; ".join(f"{c['name']} = {c['description'] or c['name']}" for c in cols)


def _ground(out, cols, index=None):
    names = {c["name"] for c in cols}
    sources, conf = [], {}
    for g in out.get("grounding") or []:
        if not isinstance(g, dict):
            continue
        field = str(g.get("field") or "")
        m = re.match(r"^rows\[(\d+)\]\.?(.*)$", field)
        if m:
            if index is not None and int(m.group(1)) != index:
                continue
            field = m.group(2) or field
        elif index is not None:
            continue
        sources += [c.get("url") for c in g.get("citations") or []
                    if isinstance(c, dict) and c.get("url")]
        if g.get("confidence") and (not names or field in names):
            conf[field] = g["confidence"]
    return list(dict.fromkeys(sources)), conf


def _row_out(d, out, cols, index=None):
    d = d if isinstance(d, dict) else {}
    row = {c["name"]: d.get(c["name"]) for c in cols}
    src, conf = _ground(out, cols, index)
    if src:
        row["_sources"] = src
    if conf:
        row["_confidence"] = conf
    return row


def _rows_of(out, cols=None):
    d = _structured(out)
    single = isinstance(d, dict) and not isinstance(d.get("rows"), list)
    if isinstance(d, dict) and isinstance(d.get("rows"), list):
        rows = d["rows"]
    elif isinstance(d, list):
        rows = d
    elif isinstance(d, dict):
        rows = [d]
    else:
        rows = []
    if not cols:
        out_rows = []
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                continue
            # A non-rows dict is one record: its grounding fields are plain names, not rows[i].name.
            src, conf = _ground(out, [], None if single else i)
            if src:
                r.setdefault("_sources", src)
            if conf:
                r.setdefault("_confidence", conf)
            out_rows.append(r)
        return out_rows
    return [_row_out(r, out, cols, i) for i, r in enumerate(rows)]


def _row_names(rows):
    names = []
    for r in rows:
        for k in r:
            if not k.startswith("_") and k not in names:
                names.append(k)
    return names


def exa_enrich(row, columns, a):
    cols = _cols(columns)
    if not cols:
        raise ProviderError("unsupported", "enrich needs a.columns (name/description/type)")
    if not isinstance(row, dict):
        raise ProviderError("unsupported", "enrich needs one input row as an object")
    eff = _effort(a)
    body = {"query": f"Enrich every input record: fill these fields from the web: {_fields_text(cols)}. "
                     "Use each record as the entity to look up, leave a field null when no source supports it, "
                     "and do not guess.",
            "effort": eff, "outputSchema": _row_schema(cols), "input": {"data": [row]}}
    budget = _budget(a, eff)
    if budget:
        body["budget"] = budget
    first, rid = _start_run(body, a)
    st = _finish_run(first, rid, a, "exa-enrich")
    out = st.get("output") or {}
    d = _structured(out)
    if not isinstance(d, dict):
        raise ProviderError("empty", "the agent returned no structured row")
    return _row_out(d, out, cols)


def exa_enrich_batch(rows, columns, a):
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    if not rows:
        return []
    cols = _cols(columns)
    if not cols:
        raise ProviderError("unsupported", "enrich_batch needs a.columns (name/description/type)")
    eff = _effort(a)
    body = {"query": f"There are {len(rows)} input records; enrich every one and return exactly {len(rows)} "
                     f"objects, in input order, inside rows: {_fields_text(cols)}. Leave a field null when no "
                     "source supports it, and do not guess.",
            "effort": eff, "outputSchema": _batch_schema(cols), "input": {"data": rows}}
    budget = _budget(a, eff)
    if budget:
        body["budget"] = budget
    first, rid = _start_run(body, a)
    st = _finish_run(first, rid, a, "exa-enrich")
    out = st.get("output") or {}
    got = _rows_of(out, cols)
    if not got:
        raise ProviderError("empty", "the agent returned no structured rows")
    if len(got) < len(rows):
        NOTES.append(f"exa: asked for {len(rows)} rows, got {len(got)}")
        got += [{c["name"]: None for c in cols} for _ in range(len(rows) - len(got))]
    if len(got) > len(rows):
        NOTES.append(f"exa: asked for {len(rows)} rows, got {len(got)}; extras dropped")
        got = got[:len(rows)]
    return got


def finish_exa_enrich(rid, max_wait):
    url_id = _path_id(rid, "exa-enrich")
    st = poll(lambda: api("exa", "GET", f"{_base()}/agent/runs/{url_id}", timeout=60),
              lambda s: s.get("status") in TERMINAL, float(max_wait), 6, f"exa-enrich:{rid}")
    if st.get("status") != "completed":
        _fail(st)
    _cost_note(st)
    return {"rows": _rows_of(st.get("output") or {}), "run": rid, "stop": st.get("stopReason")}


# ---------------------------------------------------------------- company / people


def _search_body(query, category, a, n=None):
    body = {"query": query, "type": "auto", "numResults": n or _num(a), "category": category,
            "contents": {"highlights": True}}
    if getattr(a, "include", None):
        body["includeDomains"] = _domain_list(a.include)
    return body


def _company_filters(a, body):
    f = _obj_arg(getattr(a, "filters", None), "filters")
    for k, v in f.items():
        nk = {"includeDomains": "includeDomains", "include_domains": "includeDomains",
              "excludeDomains": "excludeDomains", "exclude_domains": "excludeDomains",
              "userLocation": "userLocation", "user_location": "userLocation", "country": "userLocation",
              "numResults": "numResults", "num": "numResults"}.get(k)
        if nk:
            body[nk] = v
        else:
            NOTES.append(f"company: filter {k!r} is not an Exa search field; ignored")
    return body


def _company_records(r):
    records, seen = [], set()
    for x in r.get("results") or []:
        ents = [e for e in x.get("entities") or [] if isinstance(e, dict) and e.get("type") == "company"]
        if not ents:
            continue
        p = ents[0].get("properties") or {}
        name = p.get("name") or x.get("title") or ""
        dom = _domain(x.get("url") or "") if x.get("url") else ""
        key = ents[0].get("id") or dom or name.lower()
        if key in seen:
            continue
        seen.add(key)
        rec = {"name": name, "domain": dom, "sources": [x["url"]] if x.get("url") else []}
        if p.get("description"):
            rec["description"] = p["description"]
        if p.get("industry"):
            rec["industry"] = p["industry"]
        hq = p.get("headquarters") or {}
        hqo = {k: hq.get(k) for k in ("country", "city") if hq.get(k)}
        if hqo:
            rec["hq"] = hqo
        total = (p.get("workforce") or {}).get("total")
        if total is not None:
            rec["employees"] = total
        if p.get("foundedYear") is not None:
            rec["founded"] = p["foundedYear"]
        fin = p.get("financials") or {}
        if fin.get("revenueAnnual") is not None:
            rec["revenue"] = fin["revenueAnnual"]
        if fin.get("fundingTotal") is not None:
            rec["funding"] = fin["fundingTotal"]
        elif fin.get("fundingLatestRound"):
            rec["funding"] = fin["fundingLatestRound"]
        if p.get("socials"):
            rec["socials"] = p["socials"]
        if p.get("emails"):
            rec["emails"] = p["emails"]
        if p.get("phones"):
            rec["phones"] = p["phones"]
        if p.get("tech"):
            rec["tech"] = p["tech"]
        records.append(rec)
    return records


def _company_search(a, query):
    body = _search_body(query, "company", a)
    if getattr(a, "exclude", None):
        body["excludeDomains"] = _domain_list(a.exclude)
    body = _company_filters(a, body)
    r = api("exa", "POST", f"{_base()}/search", body=body, timeout=_timeout(a, 60))
    _warnings(r)
    recs = _company_records(r)
    if not recs and r.get("results"):
        for x in (r.get("results") or [])[:_num(a)]:
            recs.append({"name": x.get("title") or "", "domain": _domain(x.get("url") or ""),
                         "description": snip(x.get("highlights")), "sources": [x.get("url")] if x.get("url") else []})
        if recs:
            NOTES.append("company: Exa returned no typed entity payload; records are pages only")
    elif recs:
        NOTES.append("company: the entity payload has no website field; domain is the source page host")
    return recs


def exa_company(a):
    act = (getattr(a, "action", None) or "search").lower()
    if act == "search":
        q = (getattr(a, "query", None) or getattr(a, "name", None) or "").strip()
        if not q:
            raise ProviderError("unsupported", "company search needs a.query")
        recs = _company_search(a, q)
        if not recs:
            raise ProviderError("empty", "0 company records")
        return {"records": recs[:_num(a)], "mode": "search/company"}
    if act == "enrich":
        dom = getattr(a, "domain", None)
        name = getattr(a, "name", None) or getattr(a, "query", None)
        if not dom and not name:
            raise ProviderError("unsupported", "company enrich needs a.domain or a.name")
        recs = _company_search(a, _domain(dom) if dom else str(name))
        if not recs:
            raise ProviderError("empty", "0 company records")
        if dom:
            want = _domain(dom)
            match = [x for x in recs if x.get("domain") == want]
            if match:
                recs = match + [x for x in recs if x not in match]
            else:
                NOTES.append(f"company: no typed record matched {want}; showing the closest record")
            recs = recs[:1]
        return {"records": recs[:max(1, _num(a, 5))], "mode": "enrich/company"}
    raise ProviderError("unsupported", f"unknown company action {act!r} (search, enrich)")


SOCIAL_HOSTS = ("linkedin.com", "x.com", "twitter.com", "facebook.com", "github.com")


def _is_social(host):
    return any(host == h or host.endswith("." + h) for h in SOCIAL_HOSTS)


def _is_linkedin(host):
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def _people_query(q, filters):
    parts = [str(q or "").strip()]
    if not isinstance(filters, dict):
        return " ".join(p for p in parts if p)
    for k, v in filters.items():
        if k in ("includeDomains", "include_domains"):
            continue
        if k in ("excludeDomains", "exclude_domains"):
            NOTES.append("people search rejects excludeDomains; dropped")
            continue
        if v not in (None, "", []):
            parts.append(str(v))
    return " ".join(p for p in parts if p)


def _people_search(a, query, filters):
    body = _search_body(query, "people", a)
    inc = filters.get("includeDomains") or filters.get("include_domains")
    if inc:
        body["includeDomains"] = _domain_list(inc)
    if getattr(a, "since", None) or getattr(a, "until", None):
        NOTES.append("people search does not support date filters; since/until dropped")
    if getattr(a, "exclude", None):
        NOTES.append("people search rejects excludeDomains; exclude dropped")
    r = api("exa", "POST", f"{_base()}/search", body=body, timeout=_timeout(a, 60))
    _warnings(r)
    return r


def _person_rows(r):
    rows, seen = [], set()
    for x in r.get("results") or []:
        ents = [e for e in x.get("entities") or [] if isinstance(e, dict) and e.get("type") == "person"]
        if not ents:
            continue
        p = ents[0].get("properties") or {}
        name = p.get("name") or ""
        key = ents[0].get("id") or name.lower()
        if key in seen:
            continue
        seen.add(key)
        work = [w for w in p.get("workHistory") or [] if isinstance(w, dict)]
        cur = work[0] if work else {}
        company = ((cur.get("company") or {}).get("name") or "")
        url = x.get("url") or ""
        host = _host(url)
        rec = {"name": name, "title": cur.get("title") or "", "company": company,
               "domain": "" if _is_social(host) else _domain(url), "location": p.get("location") or "",
               "linkedin": url if _is_linkedin(host) else "", "email": "", "emails": [], "phones": [],
               "sources": [url] if url else []}
        rows.append(rec)
    return rows


def _person_fallback(r):
    rows = []
    for x in (r.get("results") or [])[:10]:
        url = x.get("url") or ""
        title = x.get("title") or ""
        parts = [s.strip() for s in re.split(r"\s+[-|–]\s+", title) if s.strip()]
        host = _host(url)
        rows.append({"name": parts[0] if parts else title, "title": parts[1] if len(parts) > 1 else "",
                     "company": parts[2] if len(parts) > 2 else "", "domain": "" if _is_social(host) else _domain(url),
                     "location": "", "linkedin": url if _is_linkedin(host) else "", "email": "", "emails": [],
                     "phones": [], "sources": [url] if url else []})
    if rows:
        NOTES.append("people: Exa returned no typed person payload; names and roles parsed from result titles")
    return rows


def exa_people(a):
    act = (getattr(a, "action", None) or "search").lower()
    filters = _obj_arg(getattr(a, "filters", None), "filters")
    if act == "enrich":
        li = getattr(a, "linkedin_url", None)
        email = getattr(a, "email", None)
        name = getattr(a, "name", None)
        if li:
            q = str(li)
        elif email:
            q = str(email)
        elif name:
            q = f"{name} {getattr(a, 'company', '') or ''}".strip()
        else:
            raise ProviderError("unsupported", "people enrich needs a.linkedin_url, a.email, or a.name")
        r = _people_search(a, q, filters)
        recs = _person_rows(r) or _person_fallback(r)
        if not recs:
            raise ProviderError("empty", "0 people records")
        if li:
            want = norm_url(li)
            hit = [x for x in recs if want and want in norm_url(x.get("linkedin") or "")]
            if hit:
                recs = hit + [x for x in recs if x not in hit]
        return {"records": recs[:3], "mode": "enrich/people"}
    if act != "search":
        raise ProviderError("unsupported", f"unknown people action {act!r} (search, enrich)")
    q = _people_query(getattr(a, "query", None), filters)
    if not q:
        raise ProviderError("unsupported", "people search needs a.query")
    r = _people_search(a, q, filters)
    recs = _person_rows(r) or _person_fallback(r)
    if not recs:
        raise ProviderError("empty", "0 people records")
    return {"records": recs[:_num(a)], "mode": "search/people"}


# ---------------------------------------------------------------- extract


def exa_extract(url, a):
    schema = getattr(a, "schema", None)
    prompt = getattr(a, "prompt", None)
    if not schema and not prompt:
        raise ProviderError("unsupported", "Exa extraction needs a.schema or a.prompt")
    summary = {}
    if schema:
        summary["schema"] = schema
    if prompt:
        summary["query"] = str(prompt)[:2000]
    body = {"urls": [url], "summary": summary}
    sub = getattr(a, "subpages", None)
    if sub:
        try:
            body["subpages"] = max(0, min(int(sub), 100))
        except (TypeError, ValueError):
            raise ProviderError("unsupported", "subpages must be a number")
    target = getattr(a, "subpage_target", None) or getattr(a, "subpageTarget", None)
    if target:
        body["subpageTarget"] = target if isinstance(target, list) else _text_list(target)
    r = api("exa", "POST", f"{_base()}/contents", body=body, timeout=_timeout(a, 90))
    res = r.get("results") or []
    if not res:
        st = (r.get("statuses") or [{}])[0]
        err = st.get("error") or {}
        raise ProviderError("empty", f"{err.get('tag') or st.get('status') or 'no result'}"
                            + (f" (HTTP {err['httpStatusCode']})" if err.get("httpStatusCode") else ""))
    s = res[0].get("summary")
    if s is None:
        raise ProviderError("empty", "no summary returned")
    if isinstance(s, (dict, list)):
        return s
    try:
        return json.loads(s)
    except (TypeError, json.JSONDecodeError):
        return {"text": s}


# ---------------------------------------------------------------- scholar


def _scholar_row(x):
    p = {}
    for e in x.get("entities") or []:
        if isinstance(e, dict) and e.get("type") == "publication":
            p = e.get("properties") or {}
            break
    authors = [a.get("name") for a in p.get("authors") or [] if isinstance(a, dict) and a.get("name")]
    if not authors and x.get("author"):
        authors = [x["author"]]
    year = p.get("year")
    if not year:
        try:
            year = int((x.get("publishedDate") or "")[:4])
        except ValueError:
            year = ""
    url = x.get("url") or ""
    return {"title": p.get("title") or x.get("title") or "",
            "authors": authors,
            "year": year,
            "venue": p.get("venue") or "",
            "citations": p.get("citationCount"),
            "abstract": p.get("abstract") or "",
            "url": url,
            "pdf_url": url if url.lower().endswith(".pdf") else "",
            "doi": p.get("doi") or "",
            "snippet": snip(x.get("highlights"), x.get("text")),
            "_date": x.get("publishedDate") or ""}


def exa_scholar(a):
    q = str(getattr(a, "query", None) or "").strip()
    if not q:
        raise ProviderError("unsupported", "scholar needs a query")
    authors = _text_list(getattr(a, "authors", None))
    if authors:
        q = f"{q} by {', '.join(authors)}"
        NOTES.append("scholar: Exa has no author filter; authors are added to the query")
    body = _search_body(q, "publication", a)
    since, until = _bound(getattr(a, "since", None)), _bound(getattr(a, "until", None))
    if since:
        body["startPublishedDate"] = since
    if until:
        body["endPublishedDate"] = until
    r = api("exa", "POST", f"{_base()}/search", body=body, timeout=_timeout(a, 60))
    _warnings(r)
    rows = [_scholar_row(x) for x in r.get("results") or []]
    if not rows:
        raise ProviderError("empty", "0 publications")
    sort = str(getattr(a, "sort", None) or "").lower()
    if sort in ("date", "recent", "newest"):
        rows.sort(key=lambda x: x.get("_date") or "", reverse=True)
        NOTES.append("scholar: sorted by publication date client-side; Exa has no sort parameter")
    elif sort in ("citations", "cited"):
        rows.sort(key=lambda x: x.get("citations") or 0, reverse=True)
        NOTES.append("scholar: sorted by citation count client-side")
    elif sort not in ("", "relevance", "relevant"):
        NOTES.append(f"scholar: sort {sort!r} is not supported by Exa; relevance order kept")
    for x in rows:
        x.pop("_date", None)
    return {"results": rows[:_num(a)], "mode": "publication"}


# ---------------------------------------------------------------- leads


def _exclusions(v):
    out = []
    for x in _text_list(v):
        out.append({"domain": x} if ("." in x and " " not in x) else {"name": x})
    return out


def _leads_query(q, cols, n, excl):
    txt = (f"Build a list of up to {n} rows matching this ideal-customer description: {q}. "
           f"Return exactly the rows inside `rows`, each with these fields: {_fields_text(cols)}. "
           "Every value must be supported by a source URL; leave a field null when no source supports it.")
    if excl:
        txt += " Exclude these companies/people: " + ", ".join(excl) + "."
    return txt


def exa_leads(a):
    cols = _cols(getattr(a, "columns", None))
    if not cols:
        raise ProviderError("unsupported", "leads needs a.columns (name/description/type)")
    q = str(getattr(a, "query", None) or "").strip()
    if not q:
        raise ProviderError("unsupported", "leads needs a.query (the ideal-customer description)")
    excl = _text_list(getattr(a, "exclude", None))
    eff = _effort(a)
    target = _target(a)
    body = {"query": _leads_query(q, cols, target, excl), "effort": eff, "outputSchema": _batch_schema(cols)}
    exclusion = _exclusions(excl)
    if exclusion:
        body["input"] = {"exclusion": exclusion}
    budget = _budget(a, eff)
    if budget:
        body["budget"] = budget
    first, rid = _start_run(body, a)
    st = _finish_run(first, rid, a, "exa-leads")
    out = st.get("output") or {}
    rows = _rows_of(out, cols)
    if not rows:
        raise ProviderError("empty", "the agent returned no rows")
    for r in rows:
        r.pop("_confidence", None)  # leads rows carry sources only, per the contract
    if len(rows) > target:
        NOTES.append(f"exa: asked for {target} rows, got {len(rows)}; extras dropped")
        rows = rows[:target]
    elif len(rows) < target:
        NOTES.append(f"exa: target was {target} rows, got {len(rows)}")
    return {"rows": rows, "columns": [c["name"] for c in cols],
            "mode": f"agent/{eff}/{st.get('stopReason') or 'completed'}"}


def finish_exa_leads(rid, max_wait):
    url_id = _path_id(rid, "exa-leads")
    st = poll(lambda: api("exa", "GET", f"{_base()}/agent/runs/{url_id}", timeout=60),
              lambda s: s.get("status") in TERMINAL, float(max_wait), 6, f"exa-leads:{rid}")
    if st.get("status") != "completed":
        _fail(st)
    _cost_note(st)
    rows = _rows_of(st.get("output") or {})
    for r in rows:
        r.pop("_confidence", None)  # leads rows carry sources only, per the contract
    stop = st.get("stopReason") or "completed"
    return {"rows": rows, "columns": _row_names(rows), "mode": f"agent/{stop}",
            "run": rid, "stop": st.get("stopReason")}


CAPS = {
    "decide": exa_decide,
    "monitor": exa_monitor,
    "enrich": exa_enrich,
    "enrich_batch": exa_enrich_batch,
    "company": exa_company,
    "people": exa_people,
    "extract": exa_extract,
    "scholar": exa_scholar,
    "leads": exa_leads,
}

JOBS = {  # job-handle prefix -> (op, finisher(id, max_wait))
    "exa-enrich": ("enrich", finish_exa_enrich),
    "exa-leads": ("leads", finish_exa_leads),
}
