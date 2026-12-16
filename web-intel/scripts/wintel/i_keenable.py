"""wintel.i_keenable: Keenable adapters for the professional `wi` commands (extraction, enrichment, leads, monitoring...).

CAPS maps a pro op name to its adapter; wintel/registry.py builds the tables. See reference/ARCHITECTURE.md.

Two ops: `versions` (Time Machine: snapshots of a URL, or the page text at `a.as_of`) and `monitor` (Live Monitors on
/v2/monitors). Both need KEENABLE_API_KEY; core's api() adds the X-API-Key header.
"""
from __future__ import annotations

import uuid

from wscore.core import *  # noqa: F401,F403


KEEN2 = KEEN.rsplit("/", 1)[0] + "/v2"  # Live Monitors live on v2; KEEN is the v1 search/fetch base

INTERVAL_RE = re.compile(r"^\s*(\d+)\s*([mhdw])\s*$", re.I)

ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")  # ids that may go into a URL path (ARCHITECTURE.md rule 7)

UNIT_WORDS = {"minute": "m", "minutes": "m", "min": "m", "mins": "m", "hour": "h", "hours": "h",
              "hr": "h", "hrs": "h", "day": "d", "days": "d", "week": "w", "weeks": "w"}

SINGLE_WORDS = {"hourly": "1h", "daily": "1d", "nightly": "1d", "weekly": "1w"}


def _timeout(a, default=30):
    return getattr(a, "timeout", None) or default


def _clean(d: dict) -> dict:
    """Drop the keys the API left out, so output shows only real fields."""
    return {k: v for k, v in d.items() if v is not None}


def _as_list(v) -> list:
    """A list, a comma-separated string or a single value -> list (optional fields arrive either way)."""
    if v is None or v == "":
        return []
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return list(v)


def _idem_key() -> dict:
    """A fresh key per write so http_json's automatic retry of a 5xx/429 cannot create a duplicate."""
    return {"Idempotency-Key": str(uuid.uuid4())}


def _tm_time(v, end=False) -> str:
    """RFC 3339 with a time zone, which Time Machine requires (a bare date or a zone name returns 400)."""
    text = "" if isinstance(v, dt.datetime) else str(v).strip()
    if isinstance(v, dt.datetime):
        d = v
    else:
        try:
            d = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise ProviderError("unsupported", f"Time Machine needs an RFC 3339 time with a zone, got {v!r}") from None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    if end and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):  # a bare upper-bound date covers its whole day
        d += dt.timedelta(hours=23, minutes=59, seconds=59)
    return iso_s(d)


def _tm(path: str, body: dict, a):
    """POST a Time Machine call; a 403 (feature not enabled, private URL) is a gate, not a Keenable outage."""
    try:
        return api("keenable", "POST", f"{KEEN}{path}", body=body, timeout=_timeout(a, 60))
    except ProviderError as e:
        if e.kind != "forbidden":
            raise
        if re.search(r"not enabled|\bfeature\b", e.msg, re.I):
            raise ProviderError("unsupported", f"Time Machine is gated: {e.msg}", e.status) from None
        raise ProviderError("unsupported", f"Time Machine refused the request: {e.msg}", e.status) from None


def keenable_versions(a):
    """Snapshots of one URL, or (when `a.as_of` is set) the page text as it stood at that moment."""
    url = getattr(a, "url", None) or getattr(a, "target", None)
    if not url:
        raise ProviderError("unsupported", "versions needs a URL (a.url)")
    as_of = getattr(a, "as_of", None)
    if as_of:
        return _tm_read(url, as_of, a)
    body = {"url": url}
    for key, names in (("from", ("from_", "from_date", "since")), ("to", ("to", "until"))):
        val = next((getattr(a, n, None) for n in names if getattr(a, n, None) is not None), None)
        if val is not None:
            body[key] = _tm_time(val, end=(key == "to"))
    for key in ("collapse", "limit", "cursor"):
        if getattr(a, key, None) is not None:
            body[key] = getattr(a, key)
    if getattr(a, "session_id", None):
        body["session_id"] = str(a.session_id)
    r = _tm("/time-machine/versions", body, a)
    snaps = [{"url": r.get("url") or url, "timestamp": v.get("acquired_at")} for v in r.get("versions") or []]
    out = {"snapshots": snaps, "mode": "time-machine versions (Early Access, free)"}
    if r.get("has_more") and r.get("next_cursor"):
        out["next_cursor"] = r["next_cursor"]
        NOTES.append(f"more captures: pass --cursor {r['next_cursor']}")
    return out


def _tm_read(url, as_of, a):
    body = {"urls": [url], "as_of": _tm_time(as_of)}
    mc = getattr(a, "max_chars", None)
    if mc is not None:
        body["content"] = {"max_chars": 200000 if int(mc) == 0 else int(mc)}
    if getattr(a, "session_id", None):
        body["session_id"] = str(a.session_id)
    r = _tm("/time-machine/fetch", body, a)
    results = r.get("results") or []
    hit = next((x for x in results if norm_url(x.get("url") or "") == norm_url(url)), results[0] if results else {})
    status, err = hit.get("status"), hit.get("error") or {}
    if status == "not_captured":
        raise ProviderError("empty", f"no copy of {url} captured at or before {body['as_of']}")
    if status in ("no_content", "failed"):
        kind = "empty" if status == "no_content" else "http"
        raise ProviderError(kind, f"Time Machine {status} for {url} ({err.get('code') or status}): "
                                  f"{err.get('message') or ''}".strip())
    content = hit.get("content") or ""
    if not content.strip():
        raise ProviderError("empty", f"no copy of {url} captured at or before {body['as_of']}")
    return _clean({"url": hit.get("url") or url, "title": hit.get("title") or "", "content": content,
                   "author": hit.get("author"), "date": hit.get("published_at"),
                   "as_of": r.get("as_of") or body["as_of"], "acquired_at": hit.get("acquired_at"),
                   "truncated": hit.get("truncated"),
                   "mode": "time-machine fetch (Early Access, $4 per 1,000 pages)"})


def _schedule(spec, tz=None):
    """'live', '10m'/'6h', a 5-field cron string or plain words ('every 6 hours') -> the API's schedule value."""
    if not spec:
        return None
    if isinstance(spec, dict):
        return spec
    s = " ".join(str(spec).split())
    low = s.lower()
    if low in ("live", "realtime", "real-time"):
        return "live"
    if low in SINGLE_WORDS:
        return {"interval": SINGLE_WORDS[low]}
    m = INTERVAL_RE.match(s)
    if m:
        return {"interval": f"{int(m.group(1))}{m.group(2).lower()}"}
    if len(s.split()) == 5:
        return {"cron": s, "timezone": str(tz)} if tz else {"cron": s}
    words = re.sub(r"^(every|each)\s+", "", low).split()
    if len(words) == 2 and words[0].isdigit() and words[1] in UNIT_WORDS:
        return {"interval": words[0] + UNIT_WORDS[words[1]]}
    if len(words) == 1 and words[0] in UNIT_WORDS:
        return {"interval": "1" + UNIT_WORDS[words[0]]}
    raise ProviderError("unsupported", f"can't read schedule {spec!r}: use 'live', '10m', a 5-field cron, or "
                                       f"'every 6 hours'")


def _webhook(a):
    """`a.webhook` is a URL, or a full {url, events, headers} dict; a.webhook_events / a.webhook_headers fill it in."""
    w = getattr(a, "webhook", None)
    if not w:
        return None
    if isinstance(w, dict):
        return w
    hook = {"url": str(w)}
    if getattr(a, "webhook_events", None):
        hook["events"] = _as_list(a.webhook_events)
    if getattr(a, "webhook_headers", None):
        hook["headers"] = dict(a.webhook_headers)
    return hook


def _monitor_out(m: dict) -> dict:
    search = m.get("search") or {}
    return _clean({"id": m.get("id") or m.get("monitor_id"), "status": m.get("status"),
                   "target": search.get("query") or m.get("name") or m.get("target") or "",
                   "schedule": m.get("schedule"), "events": [], "name": m.get("name"),
                   "next_delivery_at": m.get("next_delivery_at"), "paused_reason": m.get("paused_reason"),
                   "restorable_until": m.get("restorable_until")})


def _need_id(a) -> str:
    mid = getattr(a, "id", None)
    if not mid:
        raise ProviderError("unsupported", "monitor needs --id")
    mid = str(mid)
    if not ID_RE.fullmatch(mid):
        raise ProviderError("unsupported", f"monitor id {mid!r} is not a Keenable monitor id: use the id printed by "
                                           f"create/list (letters, digits, '_', '-', '.', ':')")
    return mid


def _path_id(mid: str) -> str:
    return urllib.parse.quote(mid, safe="")


def keenable_monitor(action, a):
    """Live Monitors: create, list, get, delete, events (deliveries) or run (trigger)."""
    act = (action or "").lower()
    if act == "create":
        return _mon_create(a)
    if act == "list":
        return _mon_list(a)
    if act not in ("get", "delete", "events", "deliveries", "run", "trigger"):
        raise ProviderError("unsupported", f"unknown monitor action {action!r}: create, list, get, delete, events, run")
    mid = _need_id(a)
    if act == "get":
        return _monitor_out(api("keenable", "GET", f"{KEEN2}/monitors/{_path_id(mid)}", timeout=_timeout(a)))
    if act == "delete":
        r = api("keenable", "DELETE", f"{KEEN2}/monitors/{_path_id(mid)}", timeout=_timeout(a))
        return _monitor_out(r) if r else {"id": mid, "status": "deleted"}
    if act in ("events", "deliveries"):
        return _mon_events(mid, a)
    r = api("keenable", "POST", f"{KEEN2}/monitors/{_path_id(mid)}/trigger", headers=_idem_key(), timeout=_timeout(a))
    out = {"id": mid, "status": "triggered"}
    if r:
        out["result"] = r
    return out


def _mon_create(a):
    q = getattr(a, "target", None) or getattr(a, "query", None)
    if not q:
        raise ProviderError("unsupported", "monitor create needs a target: the topic in plain words (a.target)")
    search = {"query": str(q)}
    if getattr(a, "goal", None):
        search["objective"] = str(a.goal)[:1000]
    if getattr(a, "exclude", None):
        search["exclude_domains"] = _as_list(a.exclude)[:1000]
    if getattr(a, "moderation", None):
        search["moderation"] = a.moderation
    body = {"search": search}
    if getattr(a, "min_importance", None):
        body["min_importance"] = a.min_importance
    if getattr(a, "max_results", None) is not None:
        body["max_results"] = int(a.max_results)
    if getattr(a, "snippet_max_length", None):
        body["snippet_max_length"] = int(a.snippet_max_length)
    dedupe = getattr(a, "dedupe", None)
    if dedupe is None:
        dedupe = getattr(a, "deduplicate", None)
    if dedupe is not None:
        body["deduplicate"] = bool(dedupe)
    if getattr(a, "name", None):
        body["name"] = a.name
    sched = _schedule(getattr(a, "schedule", None), getattr(a, "timezone", None) or getattr(a, "tz", None))
    if sched:
        body["schedule"] = sched
    hook = _webhook(a)
    if hook:
        body["webhook"] = hook
    r = api("keenable", "POST", f"{KEEN2}/monitors", body=body, headers=_idem_key(), timeout=_timeout(a))
    out = _monitor_out(r)
    if (r.get("webhook") or {}).get("secret"):
        out["webhook_secret"] = r["webhook"]["secret"]  # shown once, on create
    NOTES.append("each delivery with results bills $2 per 1,000 ($1 per 1,000 results past the 10th); "
                 "empty deliveries are free")
    return out


def _mon_list(a):
    params = {k: getattr(a, k, None) for k in ("status", "name", "limit", "cursor")}
    r = api("keenable", "GET", f"{KEEN2}/monitors", params=params, timeout=_timeout(a))
    rows = r.get("data") if isinstance(r.get("data"), list) else (r.get("monitors") or [])
    out = [_monitor_out(m) for m in rows]
    if r.get("has_more") and r.get("next_cursor"):
        NOTES.append(f"more monitors: pass --cursor {r['next_cursor']}")
    return out


def _after_cursor(a):
    """Keenable pages deliveries by delivery id (`after`, not a date): a date-looking --since is a clear error."""
    for name in ("after", "since"):
        val = getattr(a, name, None)
        if val is None or val == "":
            continue
        if isinstance(val, dt.datetime) or re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ].*)?", str(val).strip()):
            raise ProviderError("unsupported", f"--{name} {val!r} is a date; Keenable pages deliveries by delivery "
                                               f"id: pass the last delivery id with --after <delivery_id>")
        return str(val)
    return None


def _mon_events(mid, a):
    after = _after_cursor(a)
    path = f"{KEEN2}/monitors/{_path_id(mid)}"
    mon = _monitor_out(api("keenable", "GET", path, timeout=_timeout(a)))
    params = {"after": after, "limit": getattr(a, "limit", None)}
    r = api("keenable", "GET", f"{path}/deliveries", params=params, timeout=_timeout(a))
    rows = r.get("data") if isinstance(r.get("data"), list) else (r.get("deliveries") or [])
    events = [_delivery(d) for d in rows]
    out = _clean({"id": mid, "status": mon.get("status"), "target": mon.get("target"),
                  "schedule": mon.get("schedule"), "events": events})
    if r.get("has_more") and events and events[-1].get("id"):
        out["next_after"] = events[-1]["id"]  # deliveries are oldest first; pass the last id as `after`
        NOTES.append(f"more deliveries: pass --after {events[-1]['id']}")
    return out


def _delivery(d: dict) -> dict:
    results = [_clean({"url": x.get("url"), "title": x.get("title"), "snippet": x.get("snippet"),
                       "importance": x.get("importance"), "matched_at": x.get("matched_at"),
                       "published_at": x.get("published_at"), "duplicate_of": x.get("duplicate_of")})
               for x in d.get("results") or []]
    return _clean({"id": d.get("id"), "delivered_at": d.get("delivered_at"), "results": results,
                   "truncated": d.get("truncated"), "duplicates": d.get("duplicates"),
                   "webhook_status": d.get("webhook_status"), "webhook_status_code": d.get("webhook_status_code"),
                   "next_cursor": d.get("next_cursor"), "next_url": d.get("next_url"), "usage": d.get("usage")})


CAPS = {
    "versions": keenable_versions,
    "monitor": keenable_monitor,
}

JOBS = {}  # job-handle prefix -> (op, finisher(id, max_wait))
