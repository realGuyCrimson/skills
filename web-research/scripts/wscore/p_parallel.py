"""wscore.p_parallel: Parallel adapters for the everyday `ws` commands.

CAPS maps an op name to its adapter; registry.py builds the per-op tables from it. See reference/ARCHITECTURE.md.
"""


from __future__ import annotations

from .core import *  # noqa: F401,F403


PAR_API = "https://api.parallel.ai"
PAR_EU = "https://eu.parallel.ai"

SEARCH_MODES = ("turbo", "fast", "basic", "advanced")
SHOPPING_CONDITIONS = ("new", "used", "refurbished", "any")
FLIGHT_CABINS = ("economy", "premium_economy", "business", "first")
FLIGHT_SORTS = ("best", "price", "duration", "departure_time", "arrival_time")


# --- small helpers shared by the adapters -------------------------------------------------------------------


def _eu() -> bool:
    """WS_EU=1 sends Search and Extract to Parallel's EU endpoint (data residency).

    The EU endpoint serves Search in turbo, fast or basic mode and Extract in fast mode only."""
    return cfg("WS_EU").strip().lower() in ("1", "true", "yes", "on")


def _us_only(api_name: str) -> None:
    """The EU endpoint serves only Search (turbo/fast/basic) and Extract (fast); the rest live in the US."""
    if _eu():
        raise ProviderError("unsupported", f"parallel EU endpoint (WS_EU=1) does not serve the {api_name} API; unset WS_EU")


def _query_text(a) -> str:
    q = getattr(a, "query", "") or ""
    return " ".join(q).strip() if isinstance(q, (list, tuple)) else str(q).strip()


def _list_arg(v) -> list:
    """A comma-separated string or a list -> a list of non-empty stripped strings."""
    if not v:
        return []
    items = v if isinstance(v, (list, tuple)) else str(v).split(",")
    return [str(x).strip() for x in items if str(x).strip()]


def _codes(v) -> list:
    return [c.upper() for c in _list_arg(v)]


def _int(v, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _country(v) -> str:
    """A 2-letter ISO 3166-1 code, lowercased ('' when the value cannot be one)."""
    c = str(v or "").strip()
    return c.lower() if len(c) == 2 and c.isalpha() else ""


def _clamp(v, default: int, lo: int, hi: int) -> int:
    return min(max(_int(v, default), lo), hi)


def _number(v, what: str, cast):
    """int()/float() with a ProviderError instead of a bare ValueError for a bad flag value."""
    try:
        return cast(v.strip() if isinstance(v, str) else v)
    except (TypeError, ValueError):
        raise ProviderError("unsupported", f"{what} must be a number (got {v!r})")


def _day(v) -> str:
    """YYYY-MM-DD from a date, an aware datetime or a string."""
    if isinstance(v, dt.datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, dt.date):
        return v.isoformat()
    return str(v or "").strip()[:10]


def _as_of(v) -> str:
    """Lookback takes an ISO 8601 date or timestamp (rounded down to the hour in UTC by the API)."""
    if isinstance(v, dt.datetime):
        return v.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(v).strip()


def _lookback_error(e: ProviderError) -> ProviderError | None:
    """Lookback (as_of) is sales-gated: turn the entitlement failure into 'unsupported' so the chain moves on.

    Only a message that names lookback/as_of/entitlement is rewritten; auth, exhausted, rate and
    validation failures keep their own kind (a 401 stays `auth`, so the chain does not mistake it for
    a capability gap)."""
    if e.kind in ("auth", "exhausted", "rate", "timeout", "network", "nokey"):
        return None
    txt = (e.msg or "").lower()
    if any(w in txt for w in ("lookback", "as_of", "as-of", "entitle")):
        return ProviderError("unsupported", f"parallel Lookback (point-in-time as_of) is not enabled on this key: {e.msg[:160]}", e.status)
    return None


def _policy_bad(d: str) -> str:
    """Why Parallel's source policy would reject this entry ('' when it is fine)."""
    if "://" in d:
        return "schemes are not allowed"
    host = d.split("/", 1)[0]
    if not host or d.startswith("//"):
        return "empty domain"
    if ":" in host:
        return "ports are not allowed"
    if "?" in d or "#" in d:
        return "query strings and fragments are not allowed"
    if "@" in host:
        return "userinfo is not allowed"
    if host.startswith("*."):
        rest = host[2:]
        return "" if "." in rest and "*" not in rest else "a wildcard must be a leading *.<domain>"
    if "*" in host:
        return "a wildcard must be a leading *.<domain>"
    if host.startswith(".") and "/" not in d:
        return ""  # bare extension such as .gov or .co.uk
    if "." not in host:
        return "not a domain"
    return ""


def _source_policy(include, exclude) -> tuple:
    """include/exclude domain lists -> the two lists Parallel accepts.

    Drops entries the API would 422 on (schemes, ports, query strings, bad wildcards), removes include
    entries that also appear in exclude (the API excludes them with a warning; it is not an error) and
    enforces the 200-entry combined cap.  Every change is explained in NOTES.  If the user asked for
    include domains and none survive, there is no safe `include_domains` list to send: refuse rather
    than run the search against the whole web."""
    inc, exc = [], []
    given = _list_arg(include)
    for name, vals, out in (("include", given, inc), ("exclude", _list_arg(exclude), exc)):
        for raw in vals:
            d = re.sub(r"^https?://", "", raw, flags=re.I).rstrip("/")
            why = _policy_bad(d)
            if why:
                NOTES.append(f"parallel: dropped {name} entry {raw!r} ({why})")
            elif d and d not in out:
                out.append(d)
    both = [d for d in inc if d in exc]
    if both:
        inc = [d for d in inc if d not in exc]
        NOTES.append("parallel: entries in both include and exclude are excluded (not an error): " + ", ".join(both[:5]))
    total = len(inc) + len(exc)
    if total > 200:
        keep_inc = inc[:200]
        keep_exc = exc[:max(0, 200 - len(keep_inc))]
        NOTES.append(f"parallel: source policy allows 200 entries; kept {len(keep_inc)} include and "
                     f"{len(keep_exc)} exclude, dropped {len(inc) - len(keep_inc)} include and "
                     f"{len(exc) - len(keep_exc)} exclude")
        inc, exc = keep_inc, keep_exc
    if given and not inc:
        raise ProviderError("unsupported", "parallel: every include domain was dropped or excluded; "
                                           "refusing to run the search without the include filter")
    return inc, exc


def _rows(results: list, n: int, what: str) -> list:
    if not results:
        raise ProviderError("empty", f"0 {what}")
    return results[:n]


def _parallel_warnings(r) -> list:
    """The response `warnings` as a list; malformed values (not a list, or a single dict) are tolerated."""
    w = r.get("warnings") if isinstance(r, dict) else None
    if isinstance(w, dict):
        return [w]
    return w if isinstance(w, list) else []


# --- search / fetch -----------------------------------------------------------------------------------------


def parallel_search(a):
    """Parallel Search (POST /v1/search). Mode: --fast turbo, --deep advanced, else WS_PARALLEL_SEARCH_MODE (basic).

    On the EU endpoint (WS_EU=1) turbo, fast and basic are served; advanced falls back to basic with a NOTE."""
    eu = _eu()
    mode = (getattr(a, "mode", None) or cfg("WS_PARALLEL_SEARCH_MODE") or "basic").strip().lower()
    if mode not in SEARCH_MODES:
        mode = "basic"
    if a.fast:
        mode = "turbo"
    elif a.deep:
        mode = "advanced"
    if eu and mode == "advanced":
        NOTES.append("parallel: the EU endpoint does not serve search mode advanced; using basic")
        mode = "basic"
    inc, exc = _source_policy(getattr(a, "include", None), getattr(a, "exclude", None))
    if mode == "turbo" and any("/" in d for d in inc + exc):
        mode = "fast"  # domain/path filters are not supported in turbo; fast costs the same $1/1,000
        NOTES.append("parallel: domain/path filters are not supported in turbo mode; switched to fast")
    num = a.num
    if eu and num and num > 20:
        NOTES.append("parallel: the EU endpoint returns at most 20 results")
        num = 20
    # search_queries is required (1-3 short keyword queries); objective carries the full goal.
    queries = [a.query] + [q.strip() for q in (getattr(a, "alt_query", None) or []) if q and q.strip()]
    body = {"search_queries": queries[:3], "mode": mode, "objective": (a.objective or a.query)[:4096]}
    adv: dict = {"max_results": num}
    policy: dict = {}
    if inc:
        policy["include_domains"] = inc
    if exc:
        policy["exclude_domains"] = exc
    if a.since:
        policy["after_date"] = a.since.strftime("%Y-%m-%d")
        if now_utc() - a.since < dt.timedelta(days=2):
            NOTES.append("parallel's date filter is day-granular (after_date), so a --since under 2 days is approximate")
    if policy:
        adv["source_policy"] = policy
    if a.country:
        cc = _country(a.country)
        if cc:
            adv["location"] = cc
        else:
            NOTES.append(f"parallel: dropped country {a.country!r} (needs a 2-letter ISO 3166-1 code)")
    as_of = getattr(a, "as_of", None)
    if as_of:
        adv["fetch_policy"] = {"as_of": _as_of(as_of)}
    body["advanced_settings"] = adv
    if a.content == "text":
        body["max_chars_total"] = min(150000, a.num * max(a.snippet_chars, 4000))
    url = f"{PAR_EU}/v1/search" if eu else f"{PAR}/search"
    try:
        r = api("parallel", "POST", url, body=body, timeout=a.timeout or (60 if mode == "advanced" else 30))
    except ProviderError as e:
        err = _lookback_error(e) if as_of else None
        if err:
            raise err
        raise
    results = []
    for x in r.get("results") or []:
        pub = x.get("publish_date") or ""
        if a.until and pub:  # Parallel has no before-date filter
            try:
                if dt.date.fromisoformat(pub[:10]) > a.until.date():
                    continue
            except ValueError:
                pass
        results.append({"title": x.get("title") or "", "url": x.get("url") or "", "date": pub,
                        "snippet": "" if a.content == "none" else snip(x.get("excerpts"))})
    if a.until:
        NOTES.append("parallel has no before-date filter; results were filtered client-side by publish date")
    for w in _parallel_warnings(r):
        if isinstance(w, dict):
            msg = w.get("message") or w.get("type") or "warning"
        elif isinstance(w, str) and w.strip():
            msg = w.strip()
        else:
            continue
        NOTES.append(f"parallel: {msg}")
    results = _cap(results, num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": mode}


def _extract_call(urls, a, advanced: bool) -> dict:
    """POST /v1/extract for the given URLs (advanced mode included)."""
    eu = _eu()
    if advanced and eu:
        raise ProviderError("unsupported", "parallel Extract advanced mode is not available on the EU endpoint "
                                           "(WS_EU=1); unset WS_EU or drop --advanced")
    if advanced:
        NOTES.append("parallel: Extract advanced mode costs $5 per 1,000 URLs (fast mode is $1 per 1,000)")
    body = {"urls": list(urls)}
    adv: dict = {}
    q = getattr(a, "question", None)
    if q:
        body["objective"] = q[:2000]
    else:
        adv["full_content"] = True
        if advanced:
            body["objective"] = "Extract the full content of the page."
    if advanced:
        body["mode"] = "advanced"
    timeout = getattr(a, "timeout", None)
    server_timeout = timeout or (300 if advanced else 60)
    fetch_policy: dict = {}
    if getattr(a, "fresh", False):  # 600 s is the API minimum: anything cached longer ago than that is re-fetched live
        fetch_policy.update(max_age_seconds=600, timeout_seconds=server_timeout)
    as_of = getattr(a, "as_of", None)
    if as_of:
        fetch_policy["as_of"] = _as_of(as_of)
    if fetch_policy:
        adv["fetch_policy"] = fetch_policy
    if adv:
        body["advanced_settings"] = adv
    # Advanced mode can wait for the browser on the server: the client must outlast the server fetch timeout by 60 s.
    if advanced:
        client_timeout = max(timeout or 600, server_timeout + 60)
    else:
        client_timeout = timeout or 100
    base = f"{PAR_EU}/v1" if eu else PAR
    try:
        r = api("parallel", "POST", f"{base}/extract", body=body, timeout=client_timeout)
    except ProviderError as e:
        err = _lookback_error(e) if as_of else None
        if err:
            raise err
        raise
    for w in _parallel_warnings(r):
        if not isinstance(w, dict):
            if isinstance(w, str) and w.strip():
                NOTES.append(f"parallel: {w.strip()}")
            continue
        msg = w.get("message") or w.get("type") or "warning"
        detail = w.get("detail") if isinstance(w.get("detail"), dict) else {}
        hit_urls = detail.get("urls")
        if not isinstance(hit_urls, list):
            hit_urls = []
        if hit_urls:
            msg += " (" + ", ".join(str(u) for u in hit_urls[:5]) + ")"
        NOTES.append(f"parallel: {msg}")
    return r


def _extract_page(x: dict, url: str, a) -> dict:
    content = x.get("full_content") or ""
    passages = [p.strip() for p in (x.get("excerpts") or []) if p and p.strip()] if getattr(a, "question", None) else []
    if getattr(a, "question", None) and not passages:
        raise ProviderError("empty", "no excerpts matched the question")
    if not getattr(a, "question", None):
        check_content(content)
    out = {"url": x.get("url") or url, "title": x.get("title") or "", "content": content, "passages": passages}
    if x.get("acquired_at"):
        out["acquired_at"] = x["acquired_at"]  # Lookback: the stored copy's capture time
    if x.get("final_url"):
        out["final_url"] = x["final_url"]  # advanced mode: the page where the content was actually found
        if x["final_url"] != out["url"]:
            NOTES.append(f"parallel: content was read from {x['final_url']} (requested {out['url']})")
    return out


def parallel_fetch(url, a):
    """Parallel Extract (POST /v1/extract): full markdown, or excerpts focused on --question.

    a.advanced sends mode "advanced" (headless-browser interaction, $5/1,000 URLs, not on the EU endpoint)."""
    r = _extract_call([url], a, bool(getattr(a, "advanced", None)))
    res = r.get("results") or []
    if not res:
        e = (r.get("errors") or [{}])[0]
        code = e.get("http_status_code")
        raise ProviderError("blocked" if code in (401, 403, 429) else "empty",
                            f"{e.get('error_type') or 'no result'}" + (f" (HTTP {code})" if code else ""))
    return _extract_page(res[0], url, a)


# --- answer (Responses API) ----------------------------------------------------------------------------------


def parallel_answer(a):
    """Parallel Responses (POST /v1/responses, OpenAI-compatible, Bearer auth): low effort, --deep = medium."""
    _us_only("Responses")
    body = {"model": "parallel", "input": a.question, "reasoning": {"effort": "medium" if a.deep else "low"}}
    inc, exc = _source_policy(getattr(a, "include", None), getattr(a, "exclude", None))
    if inc or exc:
        filters: dict = {}
        if inc:
            filters["allowed_domains"] = inc
        if exc:
            filters["blocked_domains"] = exc
        body["tools"] = [{"type": "web_search", "filters": filters}]
    if a.schema:
        body["text"] = {"format": {"type": "json_schema", "name": "answer", "schema": a.schema}}
    r = api("parallel", "POST", f"{PAR}/responses", body=body, bearer=True, timeout=a.timeout or (150 if a.deep else 90))
    if r.get("error"):
        raise ProviderError("http", f"responses error: {_err_text(json.dumps(r['error']))}")
    if r.get("status") not in (None, "completed"):
        raise ProviderError("http", f"response status {r.get('status')}")
    parts, cites, seen, trail = [], [], set(), []
    for item in r.get("output") or []:
        if item.get("type") == "web_search_call":
            act = item.get("action") or {}
            if act.get("type") == "search":
                qs = act.get("queries") or ([act["query"]] if act.get("query") else [])
                trail.append({"type": "search", "queries": qs})
            elif act.get("type") == "open_page":
                trail.append({"type": "open_page", "url": act.get("url") or ""})
            continue
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") != "output_text":
                continue
            parts.append(part.get("text") or "")
            for an in part.get("annotations") or []:
                if an.get("type") == "url_citation" and an.get("url") and an["url"] not in seen:
                    seen.add(an["url"])
                    cites.append({"title": an.get("title") or "", "url": an["url"]})
    ans = r.get("output_text") or "".join(parts)
    if not ans.strip():
        raise ProviderError("empty", "no answer")
    if a.schema:
        try:
            ans = json.loads(ans)
        except json.JSONDecodeError:
            pass
    out = {"answer": ans, "citations": cites}
    if trail:
        out["trail"] = trail
    return out


# --- Images / Shopping / Flights / Places / Hotels -----------------------------------------------------------


def parallel_images(a):
    """Parallel Images (POST /v1/images/search): direct image URLs plus the page each appears on."""
    _us_only("Images")
    q = _query_text(a)
    if not q:
        raise ProviderError("unsupported", "images search needs a query")
    mode = "fast" if a.fast else ("advanced" if a.deep else (getattr(a, "mode", None) or "advanced"))
    mode = mode if mode in ("fast", "advanced") else "advanced"
    queries = [q] + [x for x in _list_arg(getattr(a, "alt_query", None))]
    num = _clamp(getattr(a, "num", None), 10, 1, 20)
    body = {"search_queries": [x[:200] for x in queries[:3]], "objective": (getattr(a, "objective", None) or q)[:5000],
            "mode": mode, "advanced_settings": {"max_results": num}}
    if getattr(a, "country", None):
        cc = _country(a.country)
        if cc:
            body["advanced_settings"]["location"] = cc
    if getattr(a, "session_id", None):
        body["session_id"] = str(a.session_id)[:1000]
    r = api("parallel", "POST", f"{PAR}/images/search", body=body, timeout=a.timeout or 45)
    results = []
    for x in r.get("results") or []:
        w, h = x.get("width"), x.get("height")
        results.append({"title": x.get("title") or "", "url": x.get("source_page_url") or "", "date": "",
                        "snippet": "", "image_url": x.get("image_url") or "",
                        "extra": f"{w}×{h}" if w and h else ""})
    return {"results": _rows(results, num, "images"), "mode": mode}


def parallel_shopping(a):
    """Parallel Shopping (POST /v1/shopping/search): buyable products with store prices."""
    _us_only("Shopping")
    q = _query_text(a)
    if not q:
        raise ProviderError("unsupported", "shopping needs a query")
    min_price = getattr(a, "min_price", None)
    max_price = getattr(a, "max_price", None)
    if max_price is not None and (max_price <= 0 or (min_price is not None and max_price < min_price)):
        raise ProviderError("unsupported", "shopping: max_price must be > 0 and >= min_price")
    condition = str(getattr(a, "condition", None) or "").strip().lower()
    if condition and condition not in SHOPPING_CONDITIONS:
        raise ProviderError("unsupported", f"shopping: condition must be one of {', '.join(SHOPPING_CONDITIONS)}")
    body: dict = {"search_queries": [x[:200] for x in ([q] + _list_arg(getattr(a, "alt_query", None)))[:5]]}
    if getattr(a, "objective", None):
        body["objective"] = str(a.objective)[:5000]
    if min_price is not None:
        body["min_price"] = min_price
    if max_price is not None:
        body["max_price"] = max_price
    if condition:
        body["condition"] = condition
    market = _country(getattr(a, "market", None) or getattr(a, "country", None))
    body["advanced_settings"] = {"max_results": _clamp(getattr(a, "num", None), 20, 1, 40)}
    if market:
        body["advanced_settings"]["location"] = market
    if getattr(a, "session_id", None):
        body["session_id"] = str(a.session_id)[:1000]
    r = api("parallel", "POST", f"{PAR}/shopping/search", body=body, timeout=a.timeout or 60)
    results = [{"title": x.get("title") or "", "price": x.get("price"), "currency": x.get("currency") or "",
                "merchant": x.get("merchant") or "", "url": x.get("url") or "",
                "image_url": x.get("image_url") or "", "rating": x.get("rating"),
                "snippet": x.get("description") or ""} for x in r.get("results") or []]
    return {"results": _rows(results, _int(getattr(a, "num", None), 20), "products"), "mode": "shopping"}


def _flight_leg(leg: dict) -> str:
    segs = leg.get("segments") or []
    nums = " + ".join(s.get("flight_number") or "" for s in segs if s.get("flight_number")) or "?"
    return (f"{nums}: {leg.get('departure_airport') or '?'} {leg.get('departure_time') or '?'}"
            f" → {leg.get('arrival_airport') or '?'} {leg.get('arrival_time') or '?'}")


def parallel_flights(a):
    """Parallel Flights (POST /v1/flights/search): one-way or round-trip itineraries."""
    _us_only("Flights")
    origins, destinations = _codes(getattr(a, "origin", None)), _codes(getattr(a, "destination", None))
    if not origins or not destinations:
        raise ProviderError("unsupported", "flights needs --from and --to (IATA or metro codes)")
    if len(origins) > 7 or len(destinations) > 7:
        raise ProviderError("unsupported", "flights: at most 7 airports on each side")
    if set(origins) & set(destinations):
        raise ProviderError("unsupported", "flights: origins and destinations must not overlap")
    depart = _day(getattr(a, "depart", None))
    try:
        depart_d = dt.date.fromisoformat(depart)
    except ValueError:
        raise ProviderError("unsupported", "flights needs --depart as YYYY-MM-DD")
    if depart_d < now_utc().date():
        raise ProviderError("unsupported", "flights: the departure date has passed")
    if len(origins) == 1 and len(destinations) == 1:
        body: dict = {"origin": origins[0], "destination": destinations[0], "departure_date": depart_d.isoformat()}
    else:
        body = {"origins": origins, "destinations": destinations, "departure_date": depart_d.isoformat()}
        NOTES.append("parallel: several origins/destinations use the deprecated origins/destinations arrays; "
                     "a single origin and destination uses the new origin/destination fields")
    ret = _day(getattr(a, "return_date", None))
    if ret:
        try:
            ret_d = dt.date.fromisoformat(ret)
        except ValueError:
            raise ProviderError("unsupported", "flights: --return must be YYYY-MM-DD")
        if ret_d < depart_d:
            raise ProviderError("unsupported", "flights: the return date is before the departure date")
        body["return_date"] = ret_d.isoformat()
    if getattr(a, "passengers", None) is not None:
        body["adults"] = _clamp(a.passengers, 1, 1, 9)
    cabin = str(getattr(a, "cabin", None) or "").strip().lower()
    if cabin:
        if cabin not in FLIGHT_CABINS:
            raise ProviderError("unsupported", f"flights: cabin must be one of {', '.join(FLIGHT_CABINS)}")
        body["cabin"] = cabin
    if getattr(a, "max_stops", None) is not None:
        stops = _number(a.max_stops, "flights: --max-stops", int)
        body["max_stops"] = min(max(stops, 0), 2)
    if getattr(a, "max_price", None) is not None:
        price = _number(a.max_price, "flights: --max-price", int)
        if price <= 0:
            raise ProviderError("unsupported", "flights: --max-price must be a positive integer")
        body["max_price"] = price
    curr = str(getattr(a, "currency", None) or "").strip().upper()
    if curr:
        body["currency"] = curr
    sort = str(getattr(a, "sort", None) or "").strip().lower()
    if sort:
        if sort not in FLIGHT_SORTS:
            raise ProviderError("unsupported", f"flights: sort must be one of {', '.join(FLIGHT_SORTS)}")
        body["sort"] = sort
    airlines = _codes(getattr(a, "airlines", None))
    if len(airlines) > 10:
        NOTES.append(f"parallel: flights accepts at most 10 airlines; dropped {', '.join(airlines[10:])} (not sent)")
        airlines = airlines[:10]
    if airlines:
        body["include_airlines"] = airlines
    body["advanced_settings"] = {"max_results": _clamp(getattr(a, "num", None), 20, 1, 20)}
    r = api("parallel", "POST", f"{PAR}/flights/search", body=body, timeout=a.timeout or 90)
    results = []
    for x in r.get("results") or []:
        leg = x.get("outbound") or {}
        inbound = x.get("inbound") or {}
        summary = _flight_leg(leg)
        if inbound:
            summary += " / return " + _flight_leg(inbound)
        segments = leg.get("segments") or [{}]
        results.append({"summary": summary, "price": x.get("price"), "currency": body.get("currency", "USD"),
                        "depart": leg.get("departure_time") or "", "arrive": leg.get("arrival_time") or "",
                        "duration": leg.get("duration_minutes"), "stops": leg.get("stops"),
                        "airline": segments[0].get("airline") or "", "url": x.get("url") or ""})
    return {"results": _rows(results, _int(getattr(a, "num", None), 20), "itineraries"), "mode": "flights"}


def parallel_places(a):
    """Parallel Places (POST /v1/places/search): businesses and points of interest near a place or point."""
    _us_only("Places")
    q = _query_text(a)
    if not q:
        raise ProviderError("unsupported", "places needs a query")
    near = getattr(a, "near", None)
    lat, lon = getattr(a, "lat", None), getattr(a, "lon", None)
    if near:
        location: dict = {"near": str(near)}
        cc = _country(getattr(a, "country", None))
        if cc:
            location["country_code"] = cc.upper()
    elif lat is not None and lon is not None:
        location = {"latitude": _number(lat, "places: --lat", float),
                    "longitude": _number(lon, "places: --lon", float)}
    else:
        raise ProviderError("unsupported", "places needs --near or --lat/--lon")
    mode = "fast" if a.fast else ("advanced" if a.deep else (getattr(a, "mode", None) or "advanced"))
    mode = mode if mode in ("fast", "advanced") else "advanced"
    body: dict = {"query": q, "location": location, "mode": mode,
                  "advanced_settings": {"max_results": _clamp(getattr(a, "num", None), 20, 1, 20)}}
    if getattr(a, "open_now", False):
        body["open_now"] = True
    if getattr(a, "max_distance", None) is not None:
        body["max_distance_km"] = _number(a.max_distance, "places: --max-distance", float)
    r = api("parallel", "POST", f"{PAR}/places/search", body=body, timeout=a.timeout or (45 if mode == "fast" else 90))
    results = []
    for x in r.get("results") or []:
        extra = []
        if x.get("distance_km") is not None:
            extra.append(f"{x['distance_km']} km")
        if x.get("open_now") is not None:
            extra.append("open now" if x["open_now"] else "closed")
        results.append({"name": x.get("name") or "", "address": x.get("address") or "",
                        "lat": x.get("latitude"), "lon": x.get("longitude"), "rating": x.get("rating"),
                        "phone": x.get("phone") or "", "url": x.get("url") or "",
                        "hours": x.get("opening_hours") or {}, "extra": " · ".join(extra),
                        "snippet": x.get("description") or ""})
    return {"results": _rows(results, _int(getattr(a, "num", None), 20), "places"), "mode": mode}


def parallel_hotels(a):
    """Parallel Hotels (POST /v1/hotels/search): hotels and vacation rentals for a stay."""
    _us_only("Hotels")
    place = getattr(a, "place", None) or getattr(a, "near", None)
    lat, lon = getattr(a, "lat", None), getattr(a, "lon", None)
    if place:
        location: dict = {"near": str(place)}
        cc = _country(getattr(a, "country", None))
        if cc:
            location["country_code"] = cc.upper()
    elif lat is not None and lon is not None:
        location = {"latitude": _number(lat, "hotels: --lat", float),
                    "longitude": _number(lon, "hotels: --lon", float)}
    else:
        raise ProviderError("unsupported", "hotels needs --near (or --lat/--lon)")
    checkin, checkout = _day(getattr(a, "checkin", None)), _day(getattr(a, "checkout", None))
    try:
        ci, co = dt.date.fromisoformat(checkin), dt.date.fromisoformat(checkout)
    except ValueError:
        raise ProviderError("unsupported", "hotels needs --check-in and --check-out as YYYY-MM-DD")
    if ci < now_utc().date():
        raise ProviderError("unsupported", "hotels: the check-in date has passed")
    if co <= ci:
        raise ProviderError("unsupported", "hotels: check-out must be after check-in")
    body: dict = {"location": location, "check_in_date": ci.isoformat(), "check_out_date": co.isoformat(),
                  "advanced_settings": {"max_results": _clamp(getattr(a, "num", None), 20, 1, 40)}}
    if getattr(a, "guests", None) is not None:
        body["adults"] = _clamp(a.guests, 2, 1, 9)
    if getattr(a, "rooms", None) is not None:
        body["rooms"] = _clamp(a.rooms, 1, 1, 9)
    children = getattr(a, "children_ages", None)
    if isinstance(children, (list, tuple)) and children:
        body["children_ages"] = [_number(x, "hotels: --children-ages", int) for x in children]
    prop = str(getattr(a, "property_type", None) or "").strip().lower()
    if prop:
        if prop not in ("hotel", "vacation_rental"):
            raise ProviderError("unsupported", "hotels: property_type must be hotel or vacation_rental")
        body["property_types"] = [prop]
    if getattr(a, "min_price", None) is not None:
        body["min_price"] = getattr(a, "min_price")
    if getattr(a, "max_price", None) is not None:
        body["max_price"] = getattr(a, "max_price")
    if getattr(a, "min_rating", None) is not None:
        body["min_rating"] = getattr(a, "min_rating")
    hotel_classes = [_number(x, "hotels: --hotel-class", int) for x in _list_arg(getattr(a, "hotel_class", None))]
    if hotel_classes:
        body["hotel_classes"] = hotel_classes
    if getattr(a, "free_cancellation", False):
        body["free_cancellation"] = True
    sort = str(getattr(a, "sort", None) or "").strip().lower()
    if sort:
        if sort not in ("relevance", "price", "rating"):
            raise ProviderError("unsupported", "hotels: sort must be relevance, price or rating")
        body["sort"] = sort
    curr = str(getattr(a, "currency", None) or "").strip().upper()
    if curr:
        body["currency"] = curr
    r = api("parallel", "POST", f"{PAR}/hotels/search", body=body, timeout=a.timeout or 90)
    results = [{"name": x.get("name") or "", "address": x.get("address") or "",
                "price": x.get("price_per_night"), "currency": x.get("currency") or body.get("currency", "USD"),
                "rating": x.get("rating"), "url": x.get("url") or "",
                "snippet": ", ".join((x.get("amenities") or [])[:8]) or x.get("property_type") or ""}
               for x in r.get("results") or []]
    return {"results": _rows(results, _int(getattr(a, "num", None), 20), "properties"), "mode": "hotels"}


# --- research (Task API) -------------------------------------------------------------------------------------


PARALLEL_PROCESSORS = {"minimal": "base", "low": "base", "medium": "core", "auto": "core",
                       "high": "pro", "xhigh": "pro", "max": "pro", "ultra": "pro"}


# published per-run prices of the Task processors (USD); used to honour --budget and the everyday cost rule
PROCESSOR_USD = {"lite": 0.005, "base": 0.01, "core": 0.025, "core2x": 0.05, "pro": 0.10}


def _remember_interaction(run_id: str | None, interaction_id: str | None) -> None:
    """Keep the last interaction ids in .state.json so `ws job <handle>` can still continue a run."""
    if not (run_id and interaction_id):
        return
    try:
        with _STATE_LOCK:
            st = _load_state()
            seen = st.setdefault("interactions", {})
            seen[run_id] = interaction_id
            for old in list(seen)[:-50]:
                seen.pop(old, None)
            _save_state(st)
    except Exception:
        pass


def _interaction_for(run_id: str):
    try:
        return (_load_state().get("interactions") or {}).get(run_id)
    except Exception:
        return None


def finish_parallel_research(rid, max_wait, interaction=None):
    st = poll(lambda: api("parallel", "GET", f"{PAR}/tasks/runs/{rid}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed", "cancelled"), max_wait, 10, f"parallel-research:{rid}")
    if st.get("status") != "completed":
        err = st.get("error") or {}
        raise ProviderError("http", f"run {st.get('status')}: {err.get('message') or _err_text(json.dumps(err))}")
    r = api("parallel", "GET", f"{PAR}/tasks/runs/{rid}/result", params={"timeout": 60}, timeout=90)
    out = r.get("output") or {}
    content = out.get("content")
    if content in (None, "", {}, []):
        raise ProviderError("empty", "run completed with no output")
    res = {"text": content if isinstance(content, str) else None,
           "structured": None if isinstance(content, str) else content,
           "grounding": out.get("basis"), "run": rid, "stop": f"processor {st.get('processor') or '?'}"}
    iid = interaction or r.get("interaction_id") or _interaction_for(rid)
    if iid:
        res["interaction"] = iid
        _remember_interaction(rid, iid)
    return res


def parallel_research(a):
    _us_only("Task")
    proc = (cfg("WS_PARALLEL_RESEARCH_PROCESSOR") or PARALLEL_PROCESSORS.get((a.effort or "auto").lower(), "pro")).strip()
    if a.schema:
        out_schema = {"type": "json", "json_schema": a.schema}
    else:
        out_schema = {"type": "text", "description": "A thorough, well-organized markdown research report that "
                                                     "answers the query, with inline citations."}
    price = PROCESSOR_USD.get(proc)
    budget = getattr(a, "budget_usd", None)
    if budget not in (None, ""):
        try:
            cap = float(budget)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"parallel research: --budget {budget!r} is not a number")
        if price is not None and cap < price:
            raise ProviderError("unsupported", f"parallel research processor {proc} costs about ${price:g} per run; "
                                               f"the ${cap:g} budget is below it (lower --effort or raise --budget)")
    body = {"input": a.query[:15000], "processor": proc, "task_spec": {"output_schema": out_schema}}
    if getattr(a, "continue_id", None):
        body["previous_interaction_id"] = str(a.continue_id)
    r = api("parallel", "POST", f"{PAR}/tasks/runs", body=body, timeout=60)
    if not r.get("run_id"):
        raise ProviderError("http", f"could not start run: {str(r)[:150]}")
    iid = r.get("interaction_id")
    _remember_interaction(r["run_id"], iid)
    return finish_parallel_research(r["run_id"], a.max_wait, iid)


# --- account -------------------------------------------------------------------------------------------------


def usage():
    """Billed usage from the Usage Data API (OAuth admin token in PARALLEL_ACCESS_TOKEN), with the monthly $5 credit."""
    token = cfg("PARALLEL_ACCESS_TOKEN")
    if not token:
        return []
    today = now_utc().date()
    start = today.replace(day=1).isoformat()
    end = (today + dt.timedelta(days=1)).isoformat()
    try:
        r = http_json("GET", f"{PAR_API}/account/service/v1/usage", headers={"Authorization": f"Bearer {token}"},
                      params={"start_date": start, "end_date": end, "interval": "monthly"}, timeout=30)
    except ProviderError:
        return []
    total, per = 0.0, {}
    for span in r.get("usage") or []:
        for item in span.get("line_items") or []:
            cents = item.get("total_cost_cents")
            if not isinstance(cents, (int, float)):
                continue
            cost = float(cents) / 100.0
            total += cost
            product = item.get("product") or "unknown"
            per[product] = per.get(product, 0.0) + cost
    lines = [f"parallel: ${total:,.2f} used {start} to {end} (before credits)"]
    for product, cost in sorted(per.items(), key=lambda kv: -kv[1])[:5]:
        lines.append(f"parallel:   {product}: ${cost:,.2f}")
    lines.append("parallel: $5.00 free credit each month (auto-applied, unused expires at month end); "
                 f"about ${max(total - 5.0, 0):,.2f} billed after it")
    return lines


CAPS = {
    "search": parallel_search,
    "search_as_of": parallel_search,  # DEFAULT_CHAINS["search_as_of"]: Parallel Lookback when a.as_of is set
    "fetch": parallel_fetch,
    "answer": parallel_answer,
    "research": parallel_research,
    "search_images": parallel_images,
    "shopping": parallel_shopping,
    "flights": parallel_flights,
    "places": parallel_places,
    "hotels": parallel_hotels,
}


# job-handle prefix -> (op, finisher(id, max_wait))
JOBS = {
    "parallel-research": ("research", finish_parallel_research),
}


# Parallel MCP 2.0 (https://mcp.parallel.ai/mcp) is an MCP server, not a plain HTTP JSON-RPC endpoint with a
# documentable tools/call (it needs the MCP initialize/session handshake), and the REST API has no anonymous
# Search/Extract. So there is no keyless adapter here.
KEYLESS = {}
