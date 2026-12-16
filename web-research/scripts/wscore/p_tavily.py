"""wscore.p_tavily: Tavily adapters for the everyday `ws` commands.

CAPS maps an op name to its adapter; registry.py builds the per-op tables from it. See reference/ARCHITECTURE.md.

Rate limits (checked 2026-12-12): since November 2026 a limit belongs to the organisation (or personal account) and is
shared by every key it owns, so a second key cannot lift a throttled org. Requests per minute: Researcher (free) 100,
PAYGO / Project / Bootstrap / Startup 1,000, Growth / Scale 1,500, Enterprise custom. Fixed endpoint caps on every plan:
/crawl 100 RPM, /map 100 RPM, /research 20 RPM; /usage is 10 requests per 10 minutes. Each request counts once whatever
its parameters are. Errors: 429 = rate limit (org-wide, optional Retry-After); 434 = flex-tier capacity (live fetching
under load, NOT credits; core maps it to kind "rate") - retry or drop max_age_hours; 432/433 = plan / pay-as-you-go
credit limits (core maps to "exhausted"); 403 on /logs is the free-plan rule there, not a credits signal.

Keyless: /search and /extract work with no account by sending X-Tavily-Access-Mode: keyless and no Authorization header
(docs.tavily.com/documentation/keyless, read 2026-12-12). Responses use the same schema as keyed calls. The fair-use cap
has no published number, and /crawl, /map and /research always need a key.
"""


from __future__ import annotations

from .core import *  # noqa: F401,F403


TAVILY_COUNTRIES = {
    "US": "united states", "GB": "united kingdom", "UK": "united kingdom", "CA": "canada", "AU": "australia",
    "NZ": "new zealand", "IE": "ireland", "DE": "germany", "FR": "france", "IT": "italy", "ES": "spain",
    "PT": "portugal", "NL": "netherlands", "BE": "belgium", "CH": "switzerland", "AT": "austria", "SE": "sweden",
    "NO": "norway", "DK": "denmark", "FI": "finland", "IS": "iceland", "PL": "poland", "CZ": "czech republic",
    "HU": "hungary", "RO": "romania", "BG": "bulgaria", "GR": "greece", "TR": "turkey", "UA": "ukraine",
    "RU": "russia", "IL": "israel", "SA": "saudi arabia", "AE": "united arab emirates", "EG": "egypt",
    "ZA": "south africa", "NG": "nigeria", "KE": "kenya", "MA": "morocco", "IN": "india", "PK": "pakistan",
    "BD": "bangladesh", "LK": "sri lanka", "CN": "china", "JP": "japan", "KR": "south korea", "TW": "taiwan",
    "SG": "singapore", "MY": "malaysia", "ID": "indonesia", "PH": "philippines", "TH": "thailand",
    "VN": "vietnam", "BR": "brazil", "AR": "argentina", "CL": "chile", "CO": "colombia", "MX": "mexico",
    "PE": "peru", "VE": "venezuela",
}

# `/search` takes the long names and the one-letter aliases; send the alias (T4).
_TAV_TIME_RANGES = {"day": "d", "week": "w", "month": "m", "year": "y",
                    "d": "d", "w": "w", "m": "m", "y": "y"}


def _tav_attr_headers(a=None) -> dict:
    """Optional attribution headers (docs: X-Session-Id, X-Human-Id, X-Project-ID), sent on every Tavily call.
    The two ids that are not per-call come from .env (TAVILY_HUMAN_ID, TAVILY_PROJECT_ID)."""
    h = {}
    sid = getattr(a, "session_id", None) if a is not None else None
    if sid:
        h["X-Session-Id"] = str(sid)
    human = cfg("TAVILY_HUMAN_ID")
    if human:
        h["X-Human-Id"] = human
    project = cfg("TAVILY_PROJECT_ID")
    if project:
        h["X-Project-ID"] = project
    return h


def _tav_call(method: str, path: str, *, a=None, keyless: bool = False, **kw) -> dict:
    """One Tavily call with the attribution headers. Keyless drops Authorization and sends the access-mode header
    instead; only /search and /extract support it."""
    headers = _tav_attr_headers(a)
    if keyless:
        headers["X-Tavily-Access-Mode"] = "keyless"
        return http_json(method, TAV + path, headers=headers, **kw)
    return api("tavily", method, TAV + path, headers=headers, **kw)


def _tav_keyless_error(e: ProviderError) -> ProviderError:
    """A keyless cap (432/433 or a credit-flavoured 429) must not pause the provider: report it as a rate limit."""
    hint = " (Tavily keyless fair-use cap; add TAVILY_API_KEY for 1,000 free credits/month)"
    if e.kind == "exhausted":
        return ProviderError("rate", f"keyless cap: {e.msg}{hint}", e.status)
    if e.kind == "rate" and e.status in (None, 429, 432, 433):
        e.msg += hint
    return e


def _tav_usage_on(a) -> bool:
    """include_usage defaults on (cost visibility); a.include_usage=False turns it off."""
    v = getattr(a, "include_usage", None)
    return True if v is None else str(v).strip().lower() not in ("0", "false", "no", "off")


def _tav_time_range(v):
    """'day'/'week'/'month'/'year' or 'd'/'w'/'m'/'y' -> the short form; anything else is ignored with a note."""
    t = (v or "").strip().lower()
    if not t:
        return ""
    if t in _TAV_TIME_RANGES:
        return _TAV_TIME_RANGES[t]
    NOTES.append(f"tavily: unknown time_range {v!r} (use day/week/month/year or d/w/m/y); ignored")
    return ""


def _tav_search_body(a):
    """Build the /search body and the depth it resolved to."""
    depth = (cfg("WS_TAVILY_SEARCH_DEPTH") or "basic").strip().lower()
    if depth not in ("basic", "advanced", "fast", "ultra-fast"):
        depth = "basic"
    if getattr(a, "fast", False):
        depth = "fast"
    elif getattr(a, "deep", False):
        depth = "advanced"
    news = getattr(a, "type", "web") == "news"
    body = {"query": a.query, "search_depth": depth, "max_results": max(1, min(20, a.num)),
            "topic": "news" if news else "general", "include_published_date": True,
            "include_usage": _tav_usage_on(a)}
    if a.num > 20:
        NOTES.append("tavily returns at most 20 results per search")
    if a.include:
        body["include_domains"] = a.include[:300]
        # prefer = a ranking boost; restrict = the hard filter the API defaults to (T5)
        body["include_domains_mode"] = "prefer" if getattr(a, "include_prefer", False) else "restrict"
        if len(a.include) > 300:
            NOTES.append("tavily takes at most 300 include domains; the rest were dropped")
    elif getattr(a, "include_prefer", False):
        NOTES.append("tavily: include_prefer needs include domains; ignored")
    if a.exclude:
        body["exclude_domains"] = a.exclude[:150]
    tr = _tav_time_range(getattr(a, "time_range", None))
    if tr:
        body["time_range"] = tr
        if a.since or a.until:
            NOTES.append("tavily: --time-range overrides --since/--until")
    elif a.since or a.until:
        if a.since and not a.until and now_utc() - a.since <= dt.timedelta(days=1, minutes=1):
            body["time_range"] = "d"
        else:
            if a.since:
                body["start_date"] = a.since.strftime("%Y-%m-%d")
            if a.until:
                body["end_date"] = a.until.strftime("%Y-%m-%d")
        body["filter_by_published_date"] = True
        NOTES.append("tavily: date filters are day-granular and drop results with no detectable publish date")
    ma = getattr(a, "max_age_hours", None)
    if ma is not None:
        try:
            ma = int(ma)
        except (TypeError, ValueError):
            NOTES.append(f"tavily: max_age_hours must be -1, 0 or 1-720 (got {ma!r}); ignored")
        else:
            if ma < -1 or ma > 720:
                NOTES.append(f"tavily: max_age_hours {ma} is outside -1..720; clamped")
                ma = max(-1, min(720, ma))
            body["max_age_hours"] = ma
    lang = str(getattr(a, "language", None) or "").strip()
    if lang:
        body["language"] = lang
        if getattr(a, "filter_by_language", False):
            body["filter_by_language"] = True
    elif getattr(a, "filter_by_language", False):
        NOTES.append("tavily: a strict language filter needs --lang; filter_by_language omitted")
    chunks = getattr(a, "chunks_per_source", None)
    if chunks is not None:
        if depth == "ultra-fast":
            NOTES.append("tavily: chunks_per_source does not apply to ultra-fast search; omitted")
        else:
            try:
                chunks = int(chunks)
            except (TypeError, ValueError):
                NOTES.append(f"tavily: chunks_per_source must be 1-3 (got {chunks!r}); ignored")
            else:
                if chunks < 1 or chunks > 3:
                    NOTES.append(f"tavily: chunks_per_source {chunks} is outside 1-3; clamped")
                body["chunks_per_source"] = max(1, min(3, chunks))
    safe = str(getattr(a, "safesearch", None) or "").strip().lower()
    if safe and safe not in ("off", "none", "false", "0", "no"):
        if depth in ("fast", "ultra-fast"):
            NOTES.append("tavily: safe_search is not supported at fast/ultra-fast depth; omitted")
        else:
            body["safe_search"] = True
    if a.country:
        name = TAVILY_COUNTRIES.get(a.country.upper())
        if news:
            NOTES.append("tavily: --country only applies to general (non-news) searches")
        elif name:
            body["country"] = name
        else:
            NOTES.append(f"tavily: no country boost for {a.country.upper()} (not in its supported list)")
    if getattr(a, "content", None) == "text":
        body["include_raw_content"] = "markdown"
    return body, depth


def _tav_search(a, keyless: bool = False):
    """The /search adapter body, keyed or keyless (identical request except the auth headers)."""
    body, depth = _tav_search_body(a)
    timeout = getattr(a, "timeout", None) or (60 if depth == "advanced" else 30)

    def run():
        try:
            r = _tav_call("POST", "/search", a=a, keyless=keyless, body=body, timeout=timeout)
        except ProviderError as e:
            if keyless:
                e = _tav_keyless_error(e)
            if e.kind == "rate" and e.status == 434 and "max_age_hours" in body:
                body.pop("max_age_hours")
                NOTES.append("tavily refused live fetching (434 flex-tier capacity); retried without max_age_hours")
                r = _tav_call("POST", "/search", a=a, keyless=keyless, body=body, timeout=timeout)
            else:
                raise e
        out = []
        for x in r.get("results") or []:
            score = x.get("score")
            text = (x.get("raw_content") if getattr(a, "content", None) == "text" and x.get("raw_content") else x.get("content")) or ""
            out.append({"title": x.get("title") or "", "url": x.get("url") or "", "date": _date10(x.get("published_date")),
                        "extra": f"score {score:.2f}" if isinstance(score, (int, float)) else "",
                        "snippet": "" if getattr(a, "content", None) == "none" else text})
        return r, _cap(out, a.num)

    r, results = run()
    if not results and body.get("country"):  # the country boost combined with domain filters sometimes returns nothing
        body.pop("country")
        NOTES.append("tavily returned nothing with the country boost, so it was retried without --country")
        r, results = run()
    if not results:
        raise ProviderError("empty", "0 results")
    want = body["max_results"]
    if len(results) < want:
        if body.get("max_age_hours") is not None:
            NOTES.append(f"tavily returned {len(results)} of {want} results: copies older than "
                         f"{body['max_age_hours']}h that could not be fetched live are dropped")
        elif body.get("filter_by_language"):
            NOTES.append(f"tavily's strict language filter returned {len(results)} of {want} results")
    credits = (r.get("usage") or {}).get("credits")
    mode = depth + (f", {credits} credit{'s' if credits != 1 else ''}" if credits is not None else "")
    if keyless:
        mode += ", keyless"
    return {"results": results, "mode": mode}


def tavily_search(a):
    """Tavily Search (POST /search). Depth: --fast fast, --deep advanced, else WS_TAVILY_SEARCH_DEPTH (basic).
    advanced costs 2 credits and measured about 5 points better than basic on the independent boards.
    Options: max_age_hours, language/filter_by_language, include_domains_mode=prefer, chunks_per_source,
    safe_search (not at fast/ultra-fast), time_range aliases, include_usage."""
    return _tav_search(a)


def tavily_search_keyless(a):
    """Tavily Search with no account: X-Tavily-Access-Mode: keyless, same body and reply, fair-use rate cap."""
    return _tav_search(a, keyless=True)


def _tav_extract(url, a, keyless: bool = False):
    """POST /extract for one URL, keyed or keyless."""
    depth = (cfg("WS_TAVILY_EXTRACT_DEPTH") or "advanced").strip().lower()
    if depth not in ("basic", "advanced"):
        depth = "advanced"
    body = {"urls": [url], "extract_depth": depth, "format": "markdown", "include_usage": _tav_usage_on(a)}
    question = getattr(a, "question", None)
    timeout = getattr(a, "timeout", None)
    if question:
        body["query"] = question[:1000]
        body["chunks_per_source"] = 5
    if timeout:
        body["timeout"] = min(60.0, max(1.0, float(timeout)))
    try:
        r = _tav_call("POST", "/extract", a=a, keyless=keyless, body=body, timeout=(timeout or 90) + 10)
    except ProviderError as e:
        raise _tav_keyless_error(e) if keyless else e
    res = r.get("results") or []
    if not res:
        f = (r.get("failed_results") or [{}])[0]
        err = str(f.get("error") or "no content returned")
        raise ProviderError("blocked" if re.search(r"block|forbid|denied|captcha|robot|\b40[13]\b", err, re.I) else "empty", err[:160])
    x = res[0]
    raw = x.get("raw_content") or ""
    _tav_credit_note(r, "extract")
    if question:
        passages = [p.strip() for p in raw.split("[...]") if p.strip()]
        if not passages:
            raise ProviderError("empty", "no passages matched the question")
        return {"url": x.get("url") or url, "title": "", "content": "", "passages": passages}
    check_content(raw)
    if "`" in raw:  # verified 2026-11-17 on docs.python.org: spaces and newlines inside code blocks are lost
        NOTES.append("tavily extract flattens code blocks (spaces/newlines lost); for code pages use context, firecrawl or parallel")
    m = re.match(r"\s*#\s+(.+)", raw)
    return {"url": x.get("url") or url, "title": m.group(1).strip() if m else "", "content": raw}


def tavily_fetch(url, a):
    """Tavily Extract (POST /extract): full markdown, or the best chunks for --question (split on its '[...]' joins).
    include_usage is on; attribution headers come from a.session_id and the TAVILY_HUMAN_ID/TAVILY_PROJECT_ID envs."""
    return _tav_extract(url, a)


def tavily_fetch_keyless(url, a):
    """Tavily Extract with no account: X-Tavily-Access-Mode: keyless, same reply shape, fair-use rate cap."""
    return _tav_extract(url, a, keyless=True)


def tavily_answer(a):
    """Tavily Search with include_answer: a short LLM answer written from the top results (cites the results)."""
    if getattr(a, "schema", None):
        raise ProviderError("unsupported", "tavily has no structured answers (use exa, parallel or context for --schema)")
    deep = getattr(a, "deep", False)
    d = "advanced" if deep else "basic"
    body = {"query": a.question, "search_depth": d, "include_answer": d, "max_results": 8, "include_usage": True}
    r = api("tavily", "POST", f"{TAV}/search", body=body, headers=_tav_attr_headers(a),
            timeout=getattr(a, "timeout", None) or (90 if deep else 45))
    ans = (r.get("answer") or "").strip()
    if not ans:
        raise ProviderError("empty", "no answer")
    cites = [{"title": x.get("title") or "", "url": x["url"]} for x in r.get("results") or [] if x.get("url")]
    NOTES.append("tavily's answer is written from the top search results; the sources listed are those results, not per-claim citations")
    return {"answer": ans, "citations": cites}


def _tav_path_regex(p: str) -> str:
    """Tavily matches select/exclude patterns against the URL path, which starts with '/'."""
    p = p.strip()
    return p if p.startswith(("/", "^", ".*")) else "/" + p


def _tav_scope(url: str) -> list:
    """Default path scope, like firecrawl's: pages under the start URL's path. For a file-like URL
    (/3/library/asyncio.html) that is its folder (/3/library/), because Tavily only follows links that match the
    pattern and a pattern as narrow as 'asyncio.*' found nothing beyond the start page (tested 2026-11-17)."""
    path = urllib.parse.urlsplit(url if "://" in url else "https://" + url).path.rstrip("/")
    if not path:
        return []
    head, _, last = path.rpartition("/")
    if "." in last:
        return [re.escape(head) + "/.*"] if head else []
    return [re.escape(path) + ".*"]


def _tav_credit_note(r, what: str) -> None:
    """include_usage reports what a call cost; 0 means below the endpoint's billing threshold, not 'free'."""
    credits = (r.get("usage") or {}).get("credits")
    if credits is None:
        return
    if credits == 0:
        NOTES.append(f"tavily {what}: usage.credits is 0 (below the endpoint's billing threshold, not necessarily free)")
    else:
        NOTES.append(f"tavily {what}: {credits} credit{'s' if credits != 1 else ''}")


def tavily_map(a):
    """Tavily Map (POST /map): a graph-traversal site map; --search becomes natural-language instructions (2x credits)."""
    body = {"url": a.url, "limit": getattr(a, "limit", 200), "max_depth": 3, "max_breadth": 100,
            "allow_external": False, "timeout": 120, "include_usage": _tav_usage_on(a)}
    scope = _tav_scope(a.url)
    if scope:
        body["select_paths"] = scope
    search = getattr(a, "search", None)
    if search:
        body["instructions"] = f"Find pages about: {search}"
    r = _tav_call("POST", "/map", a=a, body=body, timeout=getattr(a, "timeout", None) or 150)
    out = [{"url": x if isinstance(x, str) else x.get("url"), "title": ""} for x in r.get("results") or []]
    out = [x for x in out if x.get("url")]
    if not out:
        raise ProviderError("empty", "0 urls")
    _tav_credit_note(r, "map")
    return out


def tavily_crawl(a):
    """Tavily Crawl (POST /crawl): map + extract in one synchronous call (150 s server limit)."""
    include_paths = getattr(a, "include_paths", None)
    exclude_paths = getattr(a, "exclude_paths", None)
    body = {"url": a.url, "limit": getattr(a, "limit", 25), "max_depth": getattr(a, "depth", None) or 2,
            "max_breadth": 100, "allow_external": False, "format": "markdown", "extract_depth": "basic",
            "timeout": 150, "include_usage": _tav_usage_on(a)}
    if include_paths:
        body["select_paths"] = [_tav_path_regex(p) for p in include_paths]
    elif _tav_scope(a.url):
        body["select_paths"] = _tav_scope(a.url)
    if exclude_paths:
        body["exclude_paths"] = [_tav_path_regex(p) for p in exclude_paths]
    r = _tav_call("POST", "/crawl", a=a, body=body, timeout=getattr(a, "timeout", None) or 170)
    out = []
    for p in r.get("results") or []:
        content = p.get("raw_content") or ""
        m = re.match(r"\s*#\s+(.+)", content)
        out.append({"url": p.get("url") or "", "title": m.group(1).strip() if m else "", "content": content})
    out = [x for x in out if x["url"]]
    if not out:
        raise ProviderError("empty", "0 pages")
    _tav_credit_note(r, "crawl")
    return out


def _tav_prop(name: str, s) -> dict:
    """One JSON-Schema node -> Tavily's output_schema node: only object/string/integer/number/array, each with a description."""
    s = s if isinstance(s, dict) else {}
    t = s.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "string")
    if t == "object" or "properties" in s:
        t = "object"
    elif t not in ("array", "integer", "number", "string"):
        t = "string"
    desc = (s.get("description") or name.replace("_", " "))[:300]
    out = {"type": t, "description": desc + (" (true or false)" if s.get("type") == "boolean" else "")}
    if t == "object":
        props = {k: _tav_prop(k, v) for k, v in (s.get("properties") or {}).items()}
        out["properties"] = props or {"value": {"type": "string", "description": "value"}}
    elif t == "array":
        out["items"] = _tav_prop(name + " item", s.get("items") or {"type": "string"})
    return out


def _tavily_schema(s) -> dict:
    props = {k: _tav_prop(k, v) for k, v in ((s or {}).get("properties") or {}).items()}
    if not props:
        raise ProviderError("unsupported", "tavily research needs a --schema with a top-level 'properties' object")
    req = [k for k in (s.get("required") or []) if k in props] or list(props)[:1]
    return {"properties": props, "required": req}


def finish_tavily_research(rid, max_wait):
    st = poll(lambda: api("tavily", "GET", f"{TAV}/research/{rid}", headers=_tav_attr_headers(), timeout=60),
              lambda s: s.get("status") in ("completed", "failed"), max_wait, 8, f"tavily-research:{rid}")
    if st.get("status") != "completed":
        raise ProviderError("http", f"research {st.get('status')}: {_err_text(json.dumps(st))}")
    content = st.get("content")
    if content in (None, "", {}, []):
        raise ProviderError("empty", "research completed with no content")
    credits = (st.get("usage") or {}).get("credits")  # the GET reply carries no usage today; kept in case it appears
    rt = st.get("response_time")
    return {"text": content if isinstance(content, str) else None,
            "structured": None if isinstance(content, str) else content,
            "grounding": st.get("sources"), "run": rid,
            "stop": f"{credits} credits" if credits is not None else (f"ran {rt:.0f}s" if isinstance(rt, (int, float)) else "")}


def _tav_domains(v, what: str) -> list:
    """Research domain lists: at most 20 entries (include = soft preference, exclude = hard block)."""
    ds = [d for d in (v or []) if str(d).strip()]
    if len(ds) > 20:
        NOTES.append(f"tavily research takes at most 20 {what} domains; the rest were dropped")
    return ds[:20]


def tavily_research(a):
    """Tavily Research (POST /research, async). `mini` (4-110 credits) is forced unless WS_TAVILY_RESEARCH_MODEL says
    otherwise; the API's own default is `auto`, and `pro`/`auto` can spend up to 250 credits (about $2) on one run, so
    they are never picked by --effort. Honours output_length and include/exclude domains; streaming is out of scope."""
    model = (cfg("WS_TAVILY_RESEARCH_MODEL") or "mini").strip().lower()
    if model not in ("mini", "pro", "auto"):
        model = "mini"
    body = {"input": a.query[:15000], "model": model, "citation_format": "numbered"}
    if model != "mini":
        NOTES.append(f"tavily research uses the {model} model; one run can spend up to 250 credits (about $2)")
    schema = getattr(a, "schema", None)
    if schema:
        body["output_schema"] = _tavily_schema(schema)
    inc = _tav_domains(getattr(a, "include", None), "include")
    exc = _tav_domains(getattr(a, "exclude", None), "exclude")
    if inc:
        body["include_domains"] = inc
    if exc:
        body["exclude_domains"] = exc
    ol = str(getattr(a, "output_length", None) or "").strip().lower()
    if ol:
        if ol in ("short", "standard", "long"):
            body["output_length"] = ol
        else:
            NOTES.append(f"tavily research output_length must be short, standard or long (got {ol!r}); left at the default")
    r = _tav_call("POST", "/research", a=a, body=body, timeout=60)
    if not r.get("request_id"):
        raise ProviderError("http", f"could not start research: {str(r)[:150]}")
    return finish_tavily_research(r["request_id"], getattr(a, "max_wait", 480))


def usage() -> list:
    """Tavily GET /usage: plan name and credits used/limit for the key and the account. The endpoint allows 10 calls
    per 10 minutes and has no documented credit cost. Rate limits are per organisation (since Nov 2026); 429 is shared
    across every key of the org."""
    try:
        r = api("tavily", "GET", f"{TAV}/usage", headers=_tav_attr_headers(), timeout=30)
    except ProviderError as e:
        if e.kind == "nokey":
            return []
        return [f"tavily: usage unavailable ({e.kind}: {e.msg[:120]})"]
    key = r.get("key") or {}
    acc = r.get("account") or {}
    lines = []
    if acc.get("current_plan"):
        lines.append(f"tavily plan: {acc['current_plan']}")
    if key.get("limit") is not None:
        lines.append(f"tavily key: {key.get('usage', 0)} / {key['limit']} credits used")
    if acc.get("plan_limit") is not None:
        lines.append(f"tavily account: {acc.get('plan_usage', 0)} / {acc['plan_limit']} plan credits, "
                     f"{acc.get('paygo_usage', 0)} / {acc.get('paygo_limit', 0)} pay-as-you-go")
    lines.append("tavily rate limits: 100 RPM free, 1,000 RPM paid (1,500 Growth/Scale), per organisation; "
                 "crawl/map 100 RPM, research 20 RPM, /usage 10 per 10 min")
    return lines


CAPS = {
    "search": tavily_search,
    "fetch": tavily_fetch,
    "answer": tavily_answer,
    "map": tavily_map,
    "crawl": tavily_crawl,
    "research": tavily_research,
}


# job-handle prefix -> (op, finisher(id, max_wait))
JOBS = {
    "tavily-research": ("research", finish_tavily_research),
}


# adapters used instead of the keyed ones when the key is missing or the account is out of credits
KEYLESS = {
    "search": tavily_search_keyless,
    "fetch": tavily_fetch_keyless,
}
