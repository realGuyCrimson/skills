"""wscore.p_brave: Brave adapters for the everyday `ws` commands.

CAPS maps an op name to its adapter; registry.py builds the per-op tables from it. See reference/ARCHITECTURE.md.
"""


from __future__ import annotations

from .core import *  # noqa: F401,F403


# Api-Version pins, from https://api-dashboard.search.brave.com/documentation/guides/versioning (last listed = the
# current default). WS_BRAVE_API_VERSION=latest opts out and floats every endpoint on Brave's latest version.
API_VERSIONS = {
    "web/search": "2023-10-11",
    "news/search": "2023-08-17",
    "images/search": "2023-08-09",
    "llm/context": "2026-07-31",
    "web/rich": "2025-02-20",
    "local/place_search": "2026-03-04",
    "local/pois": "2024-06-11",
    "local/descriptions": "2024-06-11",
}


def _brave_headers(endpoint: str, extra=None) -> dict:
    """Api-Version for one endpoint (WS_BRAVE_API_VERSION=latest keeps Brave's current default) plus extra headers."""
    h = dict(extra or {})
    ver = cfg("WS_BRAVE_API_VERSION").strip()
    if not ver:
        ver = API_VERSIONS.get(endpoint, "")
    if ver.lower() not in ("latest", "none", "off", ""):
        h["Api-Version"] = ver
    return h


def _brave_safesearch(a, default=None):
    """a.safesearch (off / moderate / strict); absent -> the endpoint's default (None omits the parameter)."""
    v = (getattr(a, "safesearch", None) or "").strip().lower()
    if v in ("off", "moderate", "strict"):
        return v
    if v:
        NOTES.append(f"brave: safesearch {v!r} is not off/moderate/strict; using {default or 'the API default'}")
    return default


def _brave_goggles(a) -> list:
    """a.goggles as a list (a bare string is one goggle); Brave accepts at most 3."""
    g = getattr(a, "goggles", None) or []
    if isinstance(g, str):
        g = [g]
    g = [str(x).strip() for x in g if str(x).strip()]
    if len(g) > 3:
        NOTES.append("brave accepts at most 3 goggles; the others were dropped")
        g = g[:3]
    return g


def _brave_loc(a) -> dict:
    """Local-recall headers: coordinates alone suffice, otherwise X-Loc-City; one coordinate is ignored. Header
    values must be latin-1-safe, so control characters are stripped and a city that cannot be encoded is dropped."""
    lat, lon = getattr(a, "lat", None), getattr(a, "lon", None)
    city = getattr(a, "city", None)
    h = {}
    if lat is not None and lon is not None:
        h["X-Loc-Lat"] = str(lat)
        h["X-Loc-Long"] = str(lon)
    elif lat is not None or lon is not None:
        NOTES.append("brave local recall needs both --lat and --lon; the single coordinate was ignored")
    if city:
        clean = re.sub(r"[\x00-\x1f\x7f]", "", str(city)).strip()
        try:
            clean.encode("latin-1")
        except UnicodeEncodeError:
            NOTES.append("brave: --city has characters an HTTP header cannot carry (latin-1 only); the city was "
                         "dropped, use --lat/--lon for local recall")
        else:
            if clean:
                h["X-Loc-City"] = clean
    return h


def _brave_query(a, words: int, chars: int) -> str:
    """Query plus Brave search operators for the domain filters (site:a OR site:b, -site:c). A goggle replaces the
    site: chain (Brave's own advice: goggles are the supported way to boost/discard domains)."""
    query = getattr(a, "query", None) or ""
    inc, exc = getattr(a, "include", None) or [], getattr(a, "exclude", None) or []
    ops = ""
    if inc and not getattr(a, "goggles", None):
        sites = [f"site:{d}" for d in inc]
        ops += " " + (sites[0] if len(sites) == 1 else "(" + " OR ".join(sites) + ")")
    for d in exc:
        ops += f" -site:{d}"
    room_w, room_c = max(5, words - len(ops.split())), max(50, chars - len(ops))
    return " ".join(query.split()[:room_w])[:room_c] + ops


def _brave_freshness(a):
    """pd (24 h) for windows up to a day; otherwise an exact day range YYYY-MM-DDtoYYYY-MM-DD."""
    since, until = getattr(a, "since", None), getattr(a, "until", None)
    if not since and not until:
        return None
    if since and not until and now_utc() - since <= dt.timedelta(days=1, minutes=1):
        return "pd"
    start = since or dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
    end = until or now_utc()
    if since and now_utc() - since < dt.timedelta(days=3):
        NOTES.append("brave's date filter is day-granular, so a --since under 3 days is approximate")
    return f"{start:%Y-%m-%d}to{end:%Y-%m-%d}"


def _brave_age_date(src) -> str:
    """LLM Context sources carry age as [long date, YYYY-MM-DD, '380 days ago', ISO timestamp]."""
    age = (src or {}).get("age") or []
    return (age[1] if len(age) > 1 and age[1] else age[3][:10] if len(age) > 3 and age[3] else "")


def _brave_fetch_date(src) -> str:
    """YYYY-MM-DD from fetched_content_timestamp (include_fetch_metadata) when the age field is empty."""
    ts = (src or {}).get("fetched_content_timestamp")
    if isinstance(ts, (int, float)) and ts > 0:
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")
    return ""


def _brave_llm_context(a, fresh):
    """Brave LLM Context (GET /llm/context): query-ranked page chunks. Settings follow the AIMultiple benchmark
    configuration: 50 candidate URLs, lenient relevance threshold, 8,192-token budget, 4,096 tokens per URL.
    Query fidelity: spellcheck off, operators explicit, safesearch only when asked; a goggle replaces site: chains;
    X-Loc-* headers turn on local recall."""
    inc, exc = getattr(a, "include", None) or [], getattr(a, "exclude", None) or []
    num = max(1, int(getattr(a, "num", None) or 8))
    country = getattr(a, "country", None)
    thr = (cfg("WS_BRAVE_THRESHOLD") or "lenient").strip().lower()
    params = {"q": _brave_query(a, 75, 600), "count": 50, "maximum_number_of_urls": max(1, min(50, num + (3 if exc else 0))),
              "maximum_number_of_tokens": 8192, "operators": "true", "operators_fallback": "false",
              "spellcheck": "false", "freshness": fresh, "include_fetch_metadata": "true",
              "safesearch": _brave_safesearch(a), "country": country.lower() if country else None}
    if thr in ("strict", "balanced", "lenient", "disabled"):
        params["context_threshold_mode"] = thr
    if getattr(a, "content", None) == "text":
        params["maximum_number_of_tokens"] = min(32768, max(8192, num * 3000))
        params["maximum_number_of_tokens_per_url"] = 8192
    goggles = _brave_goggles(a)
    if goggles:
        params["goggles"] = goggles
    if getattr(a, "meta", None):
        params["enable_source_metadata"] = "true"
    loc = _brave_loc(a)
    if loc:
        params["enable_local"] = "true"
    r = api("brave", "GET", f"{BRV}/llm/context", params=params, headers=_brave_headers("llm/context", loc),
            timeout=getattr(a, "timeout", None) or 30)
    sources, grounding = r.get("sources") or {}, r.get("grounding") or {}
    results, dropped = [], 0
    for g in grounding.get("generic") or []:
        url = g.get("url") or ""
        if not url:
            continue
        if not _host_ok(url, inc, exc):
            dropped += 1
            continue
        s = sources.get(url) or {}
        results.append({"title": _plain(g.get("title") or s.get("title")), "url": url,
                        "date": _brave_age_date(s) or _brave_fetch_date(s),
                        "snippet": snip(g.get("snippets")),
                        "extra": (s.get("site_name") or "") if getattr(a, "meta", None) else ""})
    for m in grounding.get("map") or []:
        url = (m or {}).get("url") or ""
        if not url or not _host_ok(url, inc, exc):
            continue
        results.append({"title": _plain(m.get("name") or m.get("title")), "url": url, "date": "",
                        "snippet": snip(m.get("snippets")), "extra": "local"})
    if dropped:
        NOTES.append(f"brave: {dropped} result(s) outside the --include/--exclude domains were dropped client-side")
    if loc and not (grounding.get("poi") or grounding.get("map")):
        NOTES.append("brave: local recall was requested but the reply carried no poi/map block; your plan may not "
                     "include local results")
    results = _cap(results, num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": f"llm-context, {thr}" if thr in ("strict", "balanced", "lenient", "disabled") else "llm-context"}


def _brave_post_body(params: dict) -> dict:
    """Query parameters as a JSON body for POST /web/search (bool strings -> JSON booleans)."""
    body = {}
    for k, v in params.items():
        if v is None or v == "" or v == []:
            continue
        body[k] = (v == "true") if isinstance(v, str) and v in ("true", "false") else v
    return body


def _brave_results_page(a, fresh, news: bool):
    """Brave Web Search / News Search: titles, URLs and one description each (no page chunks). Web Search switches
    to POST above ~1,500 characters (long --include chains), which removes the URL-length ceiling."""
    inc, exc = getattr(a, "include", None) or [], getattr(a, "exclude", None) or []
    num = max(1, int(getattr(a, "num", None) or 8))
    country = getattr(a, "country", None)
    cap = 50 if news else 20
    params = {"q": _brave_query(a, 50, 400), "count": min(cap, num + (5 if exc else 0)), "freshness": fresh,
              "spellcheck": "false", "safesearch": _brave_safesearch(a, "moderate"), "operators": "true",
              "operators_fallback": "false", "country": country.upper() if country else None}
    goggles = _brave_goggles(a)
    if goggles:
        params["goggles"] = goggles
    if not news:
        params.update(result_filter="web", text_decorations="false")
    if num > cap:
        NOTES.append(f"brave returns at most {cap} results per request")
    url = f"{BRV}/{'news' if news else 'web'}/search"
    headers = _brave_headers("news/search" if news else "web/search")
    if not news and len(params["q"]) > 1500:
        NOTES.append("brave: query over 1,500 chars, sent as POST /web/search")
        r = api("brave", "POST", url, body=_brave_post_body(params), headers=headers,
                timeout=getattr(a, "timeout", None) or 30)
    else:
        r = api("brave", "GET", url, params=params, headers=headers, timeout=getattr(a, "timeout", None) or 30)
    items = r.get("results") if news else (r.get("web") or {}).get("results")
    results, dropped = [], 0
    for x in items or []:
        u = x.get("url") or ""
        if not u:
            continue
        if not _host_ok(u, inc, exc):
            dropped += 1
            continue
        date = _date10(x.get("page_age"))
        extra = (x.get("profile") or {}).get("name") or ""
        if not date and x.get("age"):
            extra = " · ".join(b for b in (x["age"], extra) if b)
        snippet = ""
        if getattr(a, "content", None) != "none":
            snippet = " … ".join(_plain(t) for t in [x.get("description")] + list(x.get("extra_snippets") or []) if t)
        results.append({"title": _plain(x.get("title")), "url": u, "date": date, "extra": extra, "snippet": snippet})
    if dropped:
        NOTES.append(f"brave: {dropped} result(s) outside the --include/--exclude domains were dropped client-side")
    results = _cap(results, num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": "news" if news else "web"}


def brave_search(a):
    """Brave: -t images -> Images Search; -t news -> News Search; --content none -> Web Search; everything else ->
    LLM Context (the endpoint the independent boards measured as Brave's best)."""
    fresh = _brave_freshness(a)
    if getattr(a, "type", "web") == "images":
        return brave_search_images(a)
    if getattr(a, "type", "web") == "news":
        return _brave_results_page(a, fresh, news=True)
    if getattr(a, "content", None) == "none":
        return _brave_results_page(a, fresh, news=False)
    return _brave_llm_context(a, fresh)


def brave_search_images(a):
    """Brave Images (GET /images/search): page URL, image URL and size. Images have no offset; count caps at 200.
    The endpoint takes no operators, so --include/--exclude are applied client-side; its safesearch accepts only
    off/strict (default strict), so a requested moderate is sent as strict."""
    raw_num = getattr(a, "num", None)
    num = max(1, min(200, int(raw_num or 8)))
    if raw_num and int(raw_num) > 200:
        NOTES.append("brave images return at most 200 results per request")
    safe = _brave_safesearch(a, "strict")
    if safe == "moderate":
        safe = "strict"
        NOTES.append("brave images take only off/strict safesearch; moderate was sent as strict")
    country = getattr(a, "country", None)
    params = {"q": " ".join((getattr(a, "query", None) or "").split())[:400], "count": num,
              "safesearch": safe, "spellcheck": "false",
              "country": country.upper() if country else None, "search_lang": getattr(a, "language", None)}
    r = api("brave", "GET", f"{BRV}/images/search", params=params, headers=_brave_headers("images/search"),
            timeout=getattr(a, "timeout", None) or 30)
    results, dropped = [], 0
    for x in r.get("results") or []:
        url = x.get("url") or ""
        if not url:
            continue
        if not _host_ok(url, getattr(a, "include", None) or [], getattr(a, "exclude", None) or []):
            dropped += 1
            continue
        props = x.get("properties") or {}
        size = f"{props.get('width')}x{props.get('height')}" if props.get("width") and props.get("height") else ""
        results.append({"title": _plain(x.get("title")), "url": url, "date": _date10(x.get("page_fetched")),
                        "extra": " · ".join(s for s in (size, x.get("source") or "") if s),
                        "snippet": _plain(x.get("source") or ""),
                        "image_url": props.get("url") or (x.get("thumbnail") or {}).get("src") or ""})
    if dropped:
        NOTES.append(f"brave: {dropped} image(s) outside the --include/--exclude domains were dropped client-side")
    results = _cap(results, num)
    if not results:
        raise ProviderError("empty", "0 images")
    return {"results": results, "mode": "images"}


def _brave_hours(x) -> str:
    """opening_hours.days (a list of day slots) as 'Mon 09:00-17:00; ...' (empty when unknown)."""
    out = []
    for day in (x.get("opening_hours") or {}).get("days") or []:
        slots = [f"{s.get('opens')}-{s.get('closes')}" for s in day or [] if s.get("opens") and s.get("closes")]
        if slots and day:
            out.append(f"{day[0].get('abbr_name') or ''} {', '.join(slots)}".strip())
    return "; ".join(out)


def _brave_place(x) -> dict:
    """One LocationResult (place search / local POIs) in the places result shape."""
    addr = (x.get("postal_address") or {}).get("displayAddress") or ""
    coords = x.get("coordinates") or []
    rating, contact, dist = x.get("rating") or {}, x.get("contact") or {}, x.get("distance") or {}
    extra = [x.get("price_range"), *[c for c in (x.get("categories") or []) if isinstance(c, str)]]
    if rating.get("reviewCount"):
        extra.append(f"{rating['reviewCount']} reviews")
    if dist.get("value") is not None:
        extra.append(f"{dist['value']} {dist.get('units') or ''}".strip())
    return {"name": _plain(x.get("title")), "address": addr,
            "lat": coords[0] if len(coords) > 0 else None, "lon": coords[1] if len(coords) > 1 else None,
            "rating": rating.get("ratingValue"), "phone": contact.get("telephone") or "",
            "url": x.get("url") or "", "hours": _brave_hours(x),
            "extra": " · ".join(str(e) for e in extra if e), "snippet": _plain(x.get("description") or "")}


def _brave_place_suggest(a, q, near, lat, lon, lang):
    """GET /local/suggest (place autocomplete near a location). Not in Brave's public OpenAPI yet: the response is
    parsed defensively as results[] of {name, kind, address} and the endpoint is UNVERIFIED."""
    params = {"q": q or None, "location": near, "latitude": lat, "longitude": lon, "search_lang": lang}
    r = api("brave", "GET", f"{BRV}/local/suggest", params=params, timeout=getattr(a, "timeout", None) or 30)
    results = []
    for x in r.get("results") or []:
        if not x:
            continue
        results.append({"name": _plain(x.get("name")), "address": x.get("address") or "",
                        "lat": x.get("latitude"), "lon": x.get("longitude"), "rating": x.get("rating"),
                        "phone": x.get("phone") or "", "url": x.get("url") or "", "hours": "",
                        "extra": x.get("kind") or "", "snippet": _plain(x.get("description") or "")})
    if not results:
        raise ProviderError("empty", "0 place suggestions")
    return {"results": results, "mode": "place-suggest"}


def _brave_describe(a, raw, results, lat, lon):
    """--describe: resolve the ephemeral place ids with /local/pois, then add /local/descriptions prose."""
    ids = [x.get("id") for x in raw if (x or {}).get("id")][:20]
    if not ids:
        NOTES.append("brave: --describe needs the ephemeral location ids from the place search; none were returned")
        return results, "place-search"
    if lat is None or lon is None:
        coords = (raw[0].get("coordinates") or []) if raw else []
        if len(coords) > 1:
            lat, lon = coords[0], coords[1]
    h = {"X-Loc-Lat": str(lat), "X-Loc-Long": str(lon)} if lat is not None and lon is not None else {}
    try:
        pois = api("brave", "GET", f"{BRV}/local/pois",
                   params={"ids": ids, "search_lang": getattr(a, "language", None),
                           "units": getattr(a, "units", None)},
                   headers=_brave_headers("local/pois", h), timeout=getattr(a, "timeout", None) or 30)
        by_id = {p.get("id"): _brave_place(p) for p in pois.get("results") or [] if p}
        desc = api("brave", "GET", f"{BRV}/local/descriptions", params={"ids": ids},
                   headers=_brave_headers("local/descriptions"), timeout=getattr(a, "timeout", None) or 30)
        d_by_id = {d.get("id"): d.get("description") for d in desc.get("results") or [] if d}
    except ProviderError as e:
        NOTES.append(f"brave: local POI/description enrichment failed ({e.kind}: {e.msg[:120]}); "
                     "returning the place search results")
        return results, "place-search"
    out = []
    for x, r in zip(raw, results):
        item = by_id.get((x or {}).get("id")) or r
        d = d_by_id.get((x or {}).get("id"))
        if d:
            item["snippet"] = d
        out.append(item)
    return out, "place-search+pois" + ("+descriptions" if d_by_id else "")


def brave_places(a):
    """Brave Local: /local/place_search (200M+ POIs), --describe adds /local/pois + /local/descriptions,
    --suggest uses /local/suggest. Brave is the only provider in the chain with POI data."""
    q = (getattr(a, "query", None) or "").strip()
    near = getattr(a, "near", None) or getattr(a, "city", None)
    lat, lon = getattr(a, "lat", None), getattr(a, "lon", None)
    lang = getattr(a, "language", None)
    num = max(1, min(100, int(getattr(a, "num", None) or 8)))
    if getattr(a, "suggest", None):
        return _brave_place_suggest(a, q, near, lat, lon, lang)
    params = {"q": q or None, "count": num, "location": near, "latitude": lat, "longitude": lon,
              "search_lang": lang, "country": (getattr(a, "country", None) or "").upper() or None,
              "units": getattr(a, "units", None), "safesearch": _brave_safesearch(a, "strict"),
              "spellcheck": "false"}
    if lat is not None and lon is not None:
        params["geoloc"] = f"{lat}x{lon}"
    r = api("brave", "GET", f"{BRV}/local/place_search", params=params,
            headers=_brave_headers("local/place_search"), timeout=getattr(a, "timeout", None) or 30)
    raw = [x for x in (r.get("results") or [])[:num] if x]
    results = [_brave_place(x) for x in raw]
    mode = "place-search"
    if getattr(a, "describe", None):
        results, mode = _brave_describe(a, raw, results, lat, lon)
    if not results:
        raise ProviderError("empty", "0 places")
    return {"results": results, "mode": mode}


# the vertical payloads /web/rich can carry, in Result.properties order
RICH_FIELDS = ("calculator", "cryptocurrency", "currency", "definitions", "formula1", "news", "packagetracker",
               "american_football", "football", "baseball", "basketball", "ice_hockey", "cricket", "stock",
               "unitconversion", "unixtimestamp", "weather")


def _rich_text(kind: str, data) -> str:
    """A short human line for a rich vertical payload (best effort; the raw data stays in .data)."""
    if isinstance(data, dict):
        for key in ("answer", "description", "title", "summary", "text"):
            v = data.get(key)
            if isinstance(v, str) and v.strip():
                return _plain(v)
        parts = []
        q = data.get("quote") or {}
        if isinstance(q, dict) and q.get("price") is not None:
            parts.append(" ".join(str(x) for x in (q.get("name"), q.get("price"), q.get("currency") or "") if x))
        cw = data.get("current_weather") or {}
        if isinstance(cw, dict) and cw.get("description"):
            parts.append(" ".join(str(x) for x in (cw.get("description"), f"{cw.get('temperature')}°C"
                                                    if cw.get("temperature") is not None else "") if x))
        if parts:
            return " · ".join(parts)
    return json.dumps(prune(data, 300), ensure_ascii=False)[:1200]


def brave_rich(a):
    """Brave Rich Search: web search with enable_rich_callback=1, then GET /web/rich?callback_key=... for live
    weather, prices, scores or package tracking. Two billed requests; needs a plan that includes rich results."""
    params = {"q": _brave_query(a, 50, 400), "count": 5, "spellcheck": "false",
              "safesearch": _brave_safesearch(a, "moderate"), "enable_rich_callback": "1"}
    r = api("brave", "GET", f"{BRV}/web/search", params=params, headers=_brave_headers("web/search"),
            timeout=getattr(a, "timeout", None) or 30)
    hint = (r.get("rich") or {}).get("hint") or {}
    key = hint.get("callback_key")
    if not key:
        NOTES.append("brave: no rich callback came back; rich results need a Search plan that includes them")
        raise ProviderError("empty", "no rich result for this query")
    rr = api("brave", "GET", f"{BRV}/web/rich", params={"callback_key": key},
             headers=_brave_headers("web/rich"), timeout=getattr(a, "timeout", None) or 30)
    items = rr.get("results") or []
    if not items:
        raise ProviderError("empty", "rich callback returned no data")
    x = items[0] or {}
    kind = x.get("subtype") or hint.get("vertical") or "rich"
    payload = x.get(kind) if isinstance(x.get(kind), dict) else \
        next((x[k] for k in RICH_FIELDS if isinstance(x.get(k), dict)), None)
    payload = payload if payload is not None else x
    NOTES.append("brave rich answers take two billed requests ($5 per 1,000 each)")
    return {"kind": kind, "data": payload, "text": _rich_text(kind, payload)}





CITE_RE = re.compile(r"<citation>(.*?)</citation>", re.S)


USAGE_RE = re.compile(r"<usage>(.*?)</usage>", re.S)


def _brave_stream(body: dict, timeout: float):
    """Run a streaming Brave Answers request -> (text with inline [n] markers, numbered citations, usage dict).
    usage repeats with running totals, so the last well-formed <usage> block is the total."""
    key = cfg(KEY_VARS["brave"])
    if not key:
        raise ProviderError("nokey", f"{KEY_VARS['brave']} is not set in .env")
    parts = []
    try:
        for ev in sse_json(f"{BRV}/chat/completions", headers={"X-Subscription-Token": key}, body=body, timeout=timeout):
            if ev.get("error"):
                raise ProviderError("http", f"answers error: {_err_text(json.dumps(ev['error']))}")
            for ch in ev.get("choices") or []:
                c = (ch.get("delta") or {}).get("content")
                if c:
                    parts.append(c)
    except ProviderError as e:
        if "OPTION_NOT_IN_PLAN" in e.msg:  # Answers is a separate Brave plan; a Search-plan key gets this 400
            raise ProviderError("forbidden", "this Brave key's plan has no Answers access (Answers and research mode "
                                             "need the separate Answers plan)", e.status)
        raise
    raw = "".join(parts)
    by_num: dict = {}

    def cite(m):
        try:
            j = json.loads(m.group(1))
        except json.JSONDecodeError:
            return ""
        n = j.get("number") or (max(by_num) + 1 if by_num else 1)
        if j.get("url"):
            by_num.setdefault(n, {"title": "", "url": j["url"]})
        return f" [{n}]"

    text = CITE_RE.sub(cite, raw)
    usage = {}
    for um in USAGE_RE.finditer(text):
        try:
            usage = json.loads(um.group(1))
        except json.JSONDecodeError:
            continue
    text = USAGE_RE.sub("", text).strip()
    return text, [by_num[n] for n in sorted(by_num)], usage


def _brave_cost_note(what: str, usage: dict):
    cost = usage.get("X-Request-Total-Cost")
    if isinstance(cost, (int, float)):
        NOTES.append(f"brave {what} cost ${cost:.4f} ({usage.get('X-Request-Queries', '?')} searches, "
                     f"{usage.get('X-Request-Tokens-In', '?')} tokens in)")


def brave_answer(a):
    """Brave Answers (POST /chat/completions, streamed): a cited answer. --deep = high search context size."""
    if getattr(a, "schema", None):
        raise ProviderError("unsupported", "brave Answers has no structured output (use exa, parallel or context for --schema)")
    body = {"messages": [{"role": "user", "content": (getattr(a, "question", None) or "")[:4000]}], "stream": True,
            "enable_citations": True, "max_completion_tokens": 2000}
    deep = getattr(a, "deep", None)
    if deep:
        body["web_search_options"] = {"search_context_size": "high"}
    text, cites, usage = _brave_stream(body, getattr(a, "timeout", None) or (120 if deep else 75))
    if not text:
        raise ProviderError("empty", "no answer")
    _brave_cost_note("answer", usage)
    return {"answer": text, "citations": cites}


def brave_research(a):
    """Brave Answers in research mode: one streamed request that runs up to N searches (no citations, no schema).
    Synchronous: there is no job handle, so --max-wait caps the time budget (Brave allows 1-300 s)."""
    if getattr(a, "schema", None):
        raise ProviderError("unsupported", "brave research mode has no structured output")
    secs = int(max(30, min(180, getattr(a, "max_wait", None) or 300)))
    try:
        queries = max(1, min(50, int(cfg("WS_BRAVE_RESEARCH_QUERIES") or 12)))
    except ValueError:
        queries = 12
    body = {"messages": [{"role": "user", "content": (getattr(a, "query", None) or "")[:4000]}], "stream": True,
            "enable_research": True, "research_maximum_number_of_seconds": secs,
            "research_maximum_number_of_queries": queries,
            "research_maximum_number_of_tokens_per_query": 4096, "max_completion_tokens": 4000}
    text, _cites, usage = _brave_stream(body, secs + 90)
    if not text:
        raise ProviderError("empty", "no research output")
    _brave_cost_note("research", usage)
    NOTES.append("brave research mode returns prose with no citations; verify claims before relying on them")
    return {"text": text, "structured": None, "grounding": None, "stop": f"up to {queries} searches in {secs}s"}


CAPS = {
    "search": brave_search,
    "search_images": brave_search_images,
    "places": brave_places,
    "rich": brave_rich,
    "answer": brave_answer,
    "research": brave_research,
}


JOBS = {}


# adapters used instead of the keyed ones when the key is missing or the account is out of credits
KEYLESS = {}
