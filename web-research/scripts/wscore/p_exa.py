"""wscore.p_exa: Exa adapters for the everyday `ws` commands.

CAPS maps an op name to its adapter; registry.py builds the per-op tables from it. See reference/ARCHITECTURE.md.
"""


from __future__ import annotations

from .core import *  # noqa: F401,F403


EU_BASE = "https://api.eu.exa.ai"

SNAPSHOT_RE = re.compile(r"snapshot", re.I)


def exa_base():
    """Exa base URL: EXA_BASE_URL wins, then WS_EU=1 selects the EU deployment, else the US endpoint."""
    base = cfg("EXA_BASE_URL")
    if base:
        return base.rstrip("/")
    if cfg("WS_EU", "0").strip().lower() in ("1", "true", "yes", "on"):
        return EU_BASE
    return EXA


def _domains(v):
    """Normalize include/exclude entries: strip a scheme and trailing slash, keep paths and *.wildcards."""
    if not v:
        return []
    items = v.split(",") if isinstance(v, str) else v
    out = []
    for d in items:
        d = re.sub(r"^https?://", "", str(d).strip(), flags=re.I).rstrip("/")
        if d and d not in out:
            out.append(d)
    return out


def _alts(v):
    if not v:
        return []
    items = [v] if isinstance(v, str) else list(v)
    return [str(q).strip() for q in items if str(q).strip()][:10]


def _snapshot_as_of(a):
    v = getattr(a, "as_of", None)
    if not v:
        return None
    return iso_z(v) if isinstance(v, dt.datetime) else str(v)


def _user_location(a):
    """userLocation as a country code or the object form with coordinates (section 24)."""
    country = getattr(a, "country", None)
    lat, lon = getattr(a, "lat", None), getattr(a, "lon", None)
    if lat is not None and lon is not None:
        loc = {"latitude": float(lat), "longitude": float(lon)}
        if country:
            loc["country"] = str(country).upper()
        return loc
    if (lat is None) != (lon is None):
        NOTES.append("exa: latitude and longitude must be sent together; userLocation used the country only")
    if country:
        return str(country).upper()
    return None


def _collect_notes(r):
    for w in r.get("warnings") or []:
        NOTES.append(f"exa warning {w.get('code') or ''}: {w.get('message') or w.get('path') or ''}".strip())
    for n in r.get("notices") or []:
        NOTES.append(f"exa notice {n.get('code') or ''}: {n.get('message') or n.get('path') or ''}".strip())


def _is_snapshot_error(e):
    """A SNAPSHOT_* code, or a plain 403, is about the plan's snapshot allowance, not the whole account."""
    return bool(SNAPSHOT_RE.search(e.msg or "")) or (e.status == 403 and e.kind == "forbidden")


def _snapshot_failed(e, what):
    """A snapshot-specific error means this account cannot do point-in-time: let the chain move on.

    Checked before the fatal kinds: a snapshot trial/plan limit can be mapped to 'exhausted' when its message
    mentions an allowance or quota, and pausing every Exa op for that would be wrong. Real exhausted/auth/rate
    errors without a snapshot code still propagate."""
    if _is_snapshot_error(e):
        NOTES.append(f"exa: {what} snapshot is not available on this plan ({e.msg}); trying another provider")
        raise ProviderError("unsupported", e.msg, e.status) from None
    raise e


def _build_search(a, query, category=None, content=None):
    """Build the /search body. Returns (body, headers)."""
    dynamic = bool(getattr(a, "dynamic", False))
    if dynamic:
        NOTES.append("exa: dynamic highlights are now the default; --dynamic no longer changes the request")
    t = "deep" if getattr(a, "deep", False) else ("lite" if getattr(a, "fast", False) else "auto")
    schema = getattr(a, "schema", None)
    if schema and t == "lite":
        t = "auto"
        NOTES.append("exa: lite rejects outputSchema, so the request used auto instead of --fast")
    snap = _snapshot_as_of(a)
    if snap and t == "deep":
        t = "auto"
        NOTES.append("exa: snapshotAsOf is not supported on deep search; used auto")

    body = {"query": query, "numResults": getattr(a, "num", None) or 8, "type": t}
    if category:
        body["category"] = category

    content = content or getattr(a, "content", "highlights")
    contents = {}
    if content == "text":
        contents["text"] = {"maxCharacters": max(getattr(a, "snippet_chars", 600) or 600, 2000)}
    elif content == "highlights":
        hl = {}
        chars = getattr(a, "snippet_chars", None)
        if chars:
            hl["maxCharacters"] = int(chars)
        contents["highlights"] = hl or True

    max_age = getattr(a, "max_age_hours", None)
    if snap:
        contents["snapshotAsOf"] = snap
        if max_age is not None:
            NOTES.append("exa: snapshotAsOf cannot be combined with maxAgeHours; maxAgeHours dropped")
    elif max_age is not None:
        if t == "lite":
            NOTES.append("exa: lite rejects maxAgeHours; the freshness cap was dropped")
        else:
            contents["maxAgeHours"] = int(max_age)
    if contents:
        body["contents"] = contents

    inc = _domains(getattr(a, "include", None))
    if inc:
        body["includeDomains"] = inc
    exc = _domains(getattr(a, "exclude", None))
    if exc:
        if category == "people":
            NOTES.append("exa: people search does not support excludeDomains; the filter was dropped")
        else:
            body["excludeDomains"] = exc

    if category not in ("people", "company"):
        if getattr(a, "since", None):
            body["startPublishedDate"] = iso_z(a.since) if isinstance(a.since, dt.datetime) else str(a.since)
        if getattr(a, "until", None):
            body["endPublishedDate"] = iso_z(a.until) if isinstance(a.until, dt.datetime) else str(a.until)

    loc = _user_location(a)
    if loc:
        body["userLocation"] = loc
    if getattr(a, "objective", None):
        body["objective"] = str(a.objective)[:4096]
    if getattr(a, "language", None):
        NOTES.append("exa: results are limited to the query's language automatically; --lang has no API parameter")

    alts = _alts(getattr(a, "alt_query", None))
    if alts:
        if t in ("deep", "deep-lite", "deep-reasoning"):
            body["additionalQueries"] = alts
        else:
            NOTES.append("exa: additionalQueries only works with a deep search type; --alt-query ignored")
    if schema:
        body["outputSchema"] = schema

    return body, None


def _post_search(body, headers, timeout, snapshot):
    try:
        return api("exa", "POST", f"{exa_base()}/search", body=body, headers=headers, timeout=timeout)
    except ProviderError as e:
        if snapshot:
            _snapshot_failed(e, "search")
        raise


def _parse_results(r):
    return [{"title": x.get("title") or "", "url": x.get("url") or "", "date": x.get("publishedDate") or "",
             "author": x.get("author") or "", "snippet": snip(x.get("highlights"), x.get("text"), x.get("summary"))}
            for x in r.get("results") or []]


def _output(r):
    """Return (synthesis, grounding) from the /search `output` object (field-level grounding, section 16)."""
    out = r.get("output")
    grounding = out.get("grounding") if isinstance(out, dict) else None
    synth = None
    if isinstance(out, dict):
        content = out.get("content")
        if content is None:
            content = out.get("text")
        if content is None and not grounding and out:
            content = out
        if isinstance(content, (dict, list)) and not content:
            content = None
        if isinstance(content, str):
            synth = content
        elif content is not None:
            synth = json.dumps(content, ensure_ascii=False)
    elif isinstance(out, str):
        synth = out
    return synth, grounding


def exa_search(a):
    cat = {"news": "news", "papers": "publication", "people": "people", "company": "company"}.get(a.type)
    body, headers = _build_search(a, a.query, category=cat)
    r = _post_search(body, headers, a.timeout or (120 if a.deep else 30), bool(_snapshot_as_of(a)))
    _collect_notes(r)
    results = _cap(_parse_results(r), a.num)
    synth, grounding = _output(r)
    if not results and not synth:
        raise ProviderError("empty", "0 results")
    if body["type"] == "lite" and a.content != "none" and a.num and len(results) < a.num:
        NOTES.append(f"exa: lite serves cached content only; {len(results)} of {a.num} requested results had a cached copy")
    out = {"results": results, "synthesis": synth, "mode": body["type"] + (f"/{cat}" if cat else "")}
    if grounding is not None:
        out["grounding"] = grounding
    return out


def exa_search_podcasts(a):
    query = (getattr(a, "query", "") or "").strip()
    if "podcast" not in query.lower():
        query = "podcast episode " + query
    body, headers = _build_search(a, query, content="highlights")
    r = _post_search(body, headers, a.timeout or 30, bool(_snapshot_as_of(a)))
    _collect_notes(r)
    results = _cap(_parse_results(r), a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": "podcasts"}


def exa_search_law(a):
    """Exa Library legal collections: normal /search restricted to exa.ai/library/legal paths."""
    query = (getattr(a, "query", "") or "").strip()
    jur = getattr(a, "jurisdiction", None)
    court = getattr(a, "court", None)
    if jur or court:
        terms = []
        if jur:
            terms.append(f"jurisdiction {jur}")
        if court:
            terms.append(f"court {court}")
        query = f"{query} {' '.join(terms)}".strip()
        NOTES.append("exa: /search has no jurisdiction or court filter; jurisdiction/court was added to the query text")
    body, headers = _build_search(a, query)
    body["includeDomains"] = ["exa.ai/library/legal"]
    if _domains(getattr(a, "include", None)):
        NOTES.append("exa: search_law is restricted to Exa Library legal paths; --include was dropped")
    if body.get("numResults", 8) > 100:
        NOTES.append("exa: /search returns at most 100 results per call")
        body["numResults"] = 100
    r = _post_search(body, headers, getattr(a, "timeout", None) or (120 if getattr(a, "deep", False) else 30),
                      bool(_snapshot_as_of(a)))
    _collect_notes(r)
    results = []
    for x in r.get("results") or []:
        extra = " · ".join(str(x[k]) for k in ("jurisdiction", "court", "courtType") if x.get(k))
        results.append({"title": x.get("title") or "", "url": x.get("url") or "",
                        "date": x.get("publishedDate") or "",
                        "snippet": snip(x.get("highlights"), x.get("text"), x.get("summary")), "extra": extra})
    results = _cap(results, getattr(a, "num", None) or 8)
    if not results:
        raise ProviderError("empty", "0 results in legal library")
    return {"results": results, "mode": body["type"] + "/legal-library"}


def _dicts(o, depth=0):
    if depth > 4:
        return
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from _dicts(v, depth + 1)
    elif isinstance(o, list):
        for v in o[:5]:
            yield from _dicts(v, depth + 1)


def _first(dicts, *keys):
    for key in keys:
        for d in dicts:
            v = d.get(key)
            if v not in (None, "", [], {}):
                return v
    return None


def _place(x):
    ds = list(_dicts(x))
    extra = {k: x[k] for k in ("entities", "extras", "metadata") if x.get(k)}
    return {
        "name": x.get("title") or _first(ds, "name") or "",
        "address": _first(ds, "address", "formattedAddress", "formatted_address", "streetAddress") or "",
        "lat": _first(ds, "latitude", "lat"),
        "lon": _first(ds, "longitude", "lng", "lon"),
        "rating": _first(ds, "rating", "averageRating", "ratingValue", "stars"),
        "phone": _first(ds, "phone", "telephone", "phoneNumber", "formattedPhone") or "",
        "url": x.get("url") or "",
        "hours": _first(ds, "openingHours", "opening_hours", "hours", "openingHoursSpecification") or "",
        "extra": extra,
        "snippet": snip(x.get("highlights"), x.get("text"), x.get("summary")),
    }


def exa_places(a):
    query = (getattr(a, "query", "") or "").strip()
    near = getattr(a, "near", None)
    if near and (getattr(a, "lat", None) is None or getattr(a, "lon", None) is None):
        query = f"{query} near {near}".strip()
    body, headers = _build_search(a, query, content="highlights")
    r = _post_search(body, headers, a.timeout or 30, bool(_snapshot_as_of(a)))
    _collect_notes(r)
    results = _cap([_place(x) for x in r.get("results") or []], a.num)
    if not results:
        raise ProviderError("empty", "0 places")
    return {"results": results, "mode": "places"}


def exa_fetch(url, a):
    body = {"urls": [url], "text": True}
    if a.question:
        body["highlights"] = {"query": a.question}
    snap = _snapshot_as_of(a)
    if snap:
        body["snapshotAsOf"] = snap
        if a.fresh:
            NOTES.append("exa: snapshotAsOf cannot be combined with a live fetch; --fresh dropped")
    elif a.fresh:
        body["maxAgeHours"] = 0
    elif getattr(a, "max_age_hours", None) is not None:
        body["maxAgeHours"] = int(a.max_age_hours)
    try:
        r = api("exa", "POST", f"{exa_base()}/contents", body=body, timeout=a.timeout or 60)
    except ProviderError as e:
        if snap:
            _snapshot_failed(e, "contents")
        raise
    res = r.get("results") or []
    if not res:
        st = (r.get("statuses") or [{}])[0]
        err = st.get("error") or {}
        raise ProviderError("empty", f"{err.get('tag') or st.get('status') or 'no result'}"
                            + (f" (HTTP {err['httpStatusCode']})" if err.get("httpStatusCode") else ""))
    x = res[0]
    content = x.get("text") or ""
    passages = texts(x.get("highlights")) if a.question else []
    if not passages:
        check_content(content)
    return {"url": x.get("url") or url, "title": x.get("title") or "", "content": content, "passages": passages}


FATAL_KINDS = ("auth", "exhausted", "rate", "network", "timeout")


def _similar_via_search(a):
    """The supported replacement for /findSimilar: /contents on the URL, then /search with a descriptive query."""
    base = exa_base()
    try:
        r = api("exa", "POST", f"{base}/contents",
                body={"urls": [a.url], "text": {"maxCharacters": 2000}}, timeout=a.timeout or 60)
    except ProviderError as e:
        if e.kind in FATAL_KINDS:
            raise
        return None
    x = (r.get("results") or [{}])[0]
    title = x.get("title") or ""
    text = collapse(x.get("text") or "")
    if not title and not text:
        return None
    query = "Pages similar to: " + (title or a.url) + (". " + text[:1200] if text else "")
    body = {"query": query, "numResults": a.num, "type": "auto", "contents": {"highlights": {"maxCharacters": 600}}}
    inc = _domains(getattr(a, "include", None))
    exc = _domains(getattr(a, "exclude", None))
    host = _host(a.url)
    if inc:
        body["includeDomains"] = inc
    if host and host not in inc and host not in exc:
        exc.append(host)
    if exc:
        body["excludeDomains"] = exc
    if getattr(a, "since", None):
        body["startPublishedDate"] = iso_z(a.since) if isinstance(a.since, dt.datetime) else str(a.since)
    try:
        r2 = api("exa", "POST", f"{base}/search", body=body, timeout=a.timeout or 30)
    except ProviderError as e:
        if e.kind in FATAL_KINDS:
            raise
        return None
    results = _cap(_parse_results(r2), a.num)
    if not results:
        return None
    return {"results": results, "mode": "search (findSimilar deprecated)"}


def exa_similar(a):
    NOTES.append("exa: /findSimilar is deprecated; using /contents + /search with a descriptive query")
    res = _similar_via_search(a)
    if res:
        return res
    body = {"url": a.url, "numResults": a.num, "excludeSourceDomain": True, "contents": {"highlights": True}}
    if a.include:
        body["includeDomains"] = _domains(a.include)
    if a.exclude:
        body["excludeDomains"] = _domains(a.exclude)
    if a.since:
        body["startPublishedDate"] = iso_z(a.since) if isinstance(a.since, dt.datetime) else str(a.since)
    r = api("exa", "POST", f"{exa_base()}/findSimilar", body=body, timeout=a.timeout or 30)
    results = _cap([{"title": x.get("title") or "", "url": x.get("url") or "", "date": x.get("publishedDate") or "",
                     "snippet": snip(x.get("highlights"), x.get("text"))} for x in r.get("results") or []], a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    NOTES.append("exa: used the deprecated /findSimilar fallback")
    return {"results": results, "mode": "findSimilar (deprecated)"}


def exa_answer(a):
    body = {"query": a.question, "text": False, "model": "exa-pro" if a.deep else "exa"}
    if a.schema:
        body["outputSchema"] = a.schema
    r = api("exa", "POST", f"{exa_base()}/answer", body=body, timeout=a.timeout or 120)
    ans = r.get("answer")
    if not ans:
        raise ProviderError("empty", "no answer")
    return {"answer": ans, "citations": [{"title": c.get("title") or "", "url": c.get("url") or ""}
                                         for c in r.get("citations") or []]}


def finish_exa_research(rid, max_wait):
    st = poll(lambda: api("exa", "GET", f"{exa_base()}/agent/runs/{rid}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed", "cancelled"), max_wait, 6, f"exa-research:{rid}")
    if st.get("status") != "completed":
        raise ProviderError("http", f"run {st.get('status')} ({st.get('stopReason') or 'no stopReason'}): "
                                    f"{_err_text(json.dumps(st.get('error') or {}))}")
    out = st.get("output") or {}
    res = {"text": out.get("text"), "structured": out.get("structured"), "grounding": out.get("grounding"),
           "run": rid, "stop": st.get("stopReason")}
    if "costDollars" in st:
        res["cost"] = st.get("costDollars")
    if "usage" in st:
        res["usage"] = st.get("usage")
    return res


def cancel_exa_research(rid):
    r = api("exa", "POST", f"{exa_base()}/agent/runs/{rid}/stop", timeout=30)
    return str(r.get("status") or "stopped")


RESEARCH_EFFORT_COST = {"minimal": 0.012, "low": 0.025, "medium": 0.10, "high": 0.50, "xhigh": 1.00}


def exa_research(a):
    effort = (getattr(a, "effort", None) or "auto").strip().lower()
    budget_usd = getattr(a, "budget_usd", None)
    duration = getattr(a, "max_duration", None) or getattr(a, "max_duration_seconds", None)
    if effort == "auto" and not budget_usd:
        effort = "low"
        NOTES.append("exa: effort auto is metered (Exa's default cap is $5); without --budget the run used the "
                     f"fixed low effort (${RESEARCH_EFFORT_COST['low']:.3f}). Pass --budget to allow metered spend")
    if effort == "max":
        effort = "ultra"  # Exa has no "max"; ultra is its top tier
    if effort == "ultra" and not budget_usd:
        effort = "xhigh"
        NOTES.append("exa: --effort ultra needs --budget (budget.maxCostDollars); using xhigh instead")
    body = {"query": a.query, "effort": effort}
    if a.schema:
        body["outputSchema"] = a.schema
    if getattr(a, "continue_id", None):
        body["previousRunId"] = a.continue_id
    budget = {}
    if budget_usd not in (None, ""):
        try:
            cost = float(budget_usd)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"exa research: --budget {budget_usd!r} is not a number")
        if cost < 1.0:
            raise ProviderError("unsupported", f"exa research: budget.maxCostDollars is at least $1; the ${cost:g} "
                                               "cap cannot be honoured, so the run was not started")
        capped = min(cost, 100.0)
        if capped != cost:
            NOTES.append(f"exa: budget.maxCostDollars accepts $1 to $100; clamped ${cost:g} to ${capped:g}")
        budget["maxCostDollars"] = capped
    if duration:
        if effort == "ultra":
            try:
                wanted = float(duration)
            except (TypeError, ValueError):
                raise ProviderError("unsupported", f"exa research: --max-duration {duration!r} is not a number")
            secs = int(min(max(wanted, 300), 10800))
            if secs != wanted:
                NOTES.append(f"exa: budget.maxDurationSeconds accepts 300 to 10,800s; clamped {wanted:g} to {secs}")
            budget["maxDurationSeconds"] = secs
        else:
            NOTES.append("exa: budget.maxDurationSeconds works only with effort ultra; the duration cap was dropped")
    if budget:
        body["budget"] = budget
    r = api("exa", "POST", f"{exa_base()}/agent/runs", body=body, timeout=60)
    if not r.get("id"):
        raise ProviderError("http", f"could not start run: {str(r)[:150]}")
    if r.get("status") == "completed":
        return finish_exa_research(r["id"], 0)
    return finish_exa_research(r["id"], a.max_wait)


CAPS = {
    "search": exa_search,
    "search_as_of": exa_search,  # DEFAULT_CHAINS["search_as_of"]: exa_search sends contents.snapshotAsOf
    "search_podcasts": exa_search_podcasts,
    "search_law": exa_search_law,
    "places": exa_places,
    "fetch": exa_fetch,
    "similar": exa_similar,
    "answer": exa_answer,
    "research": exa_research,
}


# job-handle prefix -> (op, finisher(id, max_wait))
JOBS = {
    "exa-research": ("research", finish_exa_research),
}


# job-handle prefix -> cancel(id) -> str
CANCEL = {
    "exa-research": cancel_exa_research,
}


# adapters used instead of the keyed ones when the key is missing or the account is out of credits
KEYLESS = {}
