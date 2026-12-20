"""wscore.p_context: context.dev adapters for the everyday `ws` commands.

CAPS maps an op name to its adapter; registry.py builds the per-op tables from it. See reference/ARCHITECTURE.md.

Cost model (context.dev credits, from docs.context.dev/account/credits):
- Search 1 per 10 results; highlights +1 per 10 results; Markdown +1 per result.
- Scrape 1 base, 2 with browser actions; +1 with highlights, +4 JSON extraction, +1 product,
  +1 screenshot, +1 network capture, +1 per PDF page recovered by OCR.
- Map 1, or 2 with `search`. Crawl 1 per page. Answers 10 (fast) / 100 (ultra, the API default).
- Scholar 1 per 10 papers. People Search 10 (fast/explicit) or 50 (ultra) per page.
  Company Search 2 (fast) or 10 (ultra) per page.
- Keyless Web Search / Web Scrape (no API key) are never billed.
`key_metadata.credits_consumed` in a response tells what a call actually cost; it is folded into `mode`.
KEYLESS uses the anonymous s.context.dev / r.context.dev shortcuts whenever the key is missing or the account is
paused for credits (core.run_chain picks it); those requests are rate-limited and never billed.
price.context.dev is a free keyless geo-pricing tool (default 14 countries; more countries or X-No-Cache need the key).
"""


from __future__ import annotations

import ipaddress
import math

from .core import *  # noqa: F401,F403


CTX_KEYLESS_SEARCH = "https://s.context.dev"  # keyless search shortcut: GET <host>/<query>
CTX_KEYLESS_READ = "https://r.context.dev"    # keyless reader shortcut: GET <host>/<url>
CTX_PRICE = "https://price.context.dev/"      # free/keyless geo-pricing comparison; >14 countries or fresh need a key
CTX_PRICE_KEYLESS_COUNTRIES = 14

DAY_MS = 86_400_000
CTX_ULTRA_USD = 0.30  # rough upper cost of a 100-credit ultra answer; fast is 10 credits


def _keyless_refuse(op, a, names):
    """The anonymous endpoints are bare-bones: refuse rather than silently drop an option that changes the result."""
    asked = [n for n in names if getattr(a, n, None)]
    if asked:
        raise ProviderError("unsupported", f"context keyless {op} cannot honour: {', '.join(asked)}")


def _freshness(since):
    age = now_utc() - since
    if age <= dt.timedelta(days=1, minutes=1):
        return "last_24_hours"
    if age <= dt.timedelta(days=7, minutes=1):
        return "last_week"
    if age <= dt.timedelta(days=31):
        return "last_month"
    return "last_year"


def _list(v):
    """A list option from argparse (list), a comma-separated string, or None -> clean list of strings."""
    if v is None:
        return []
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    if isinstance(v, (list, tuple, set)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [str(v).strip()] if str(v).strip() else []


def _credit_mode(mode, r):
    """Append the credits this response reports (`key_metadata`) to the mode string when known."""
    km = r.get("key_metadata") if isinstance(r, dict) else None
    if isinstance(km, dict) and km.get("credits_consumed") is not None:
        n = km["credits_consumed"]
        return f"{mode} · {n} credit" + ("" if n == 1 else "s")
    return mode


def _cache_note(r):
    """Warn when a page is served from cache and more than a day old; return the metadata for the result.

    Uses the JSON body's `cache_metadata`; the `X-Context-Cache` response header is not exposed by core.http_json.
    """
    c = r.get("cache_metadata") if isinstance(r, dict) else None
    if not isinstance(c, dict):
        return None
    if c.get("status") == "hit":
        days = int((c.get("age_ms") or 0) // DAY_MS)
        if days >= 1:
            NOTES.append(f"page served from cache, {days} day{'' if days == 1 else 's'} old")
    return c


def _proxy(v):
    """`http://user:pass@host:8080` or `host:8080` -> context.dev `sharedParams.customProxy` object."""
    if isinstance(v, dict):
        return v
    s = str(v or "").strip()
    if "://" in s:
        s = s.split("://", 1)[1]
    user = pw = None
    if "@" in s:
        cred, s = s.rsplit("@", 1)
        user, _, pw = cred.partition(":")
    host, _, port = s.partition(":")
    if not host or not port.isdigit():
        raise ProviderError("unsupported", "a.proxy must be host:port, e.g. proxy.example.net:8080")
    out = {"host": host, "port": int(port)}
    if user:
        out["username"] = user
    if pw:
        out["password"] = pw
    return out


def _fetch_shared(a):
    """Build `sharedParams` for Scrape from the optional fetch fields (only when requested)."""
    sp = {"mainContentOnly": not getattr(a, "full_page", False)}
    inc = _list(getattr(a, "include_selectors", None))
    exc = _list(getattr(a, "exclude_selectors", None))
    if inc:
        sp["includeSelectors"] = inc[:50]
    if exc:
        sp["excludeSelectors"] = exc[:50]
    frames = getattr(a, "include_frames", None)
    if frames is not None:
        sp["includeFrames"] = bool(frames)
    country = getattr(a, "country", None)
    if country:
        sp["country"] = str(country).strip().upper()
    if getattr(a, "proxy", None):
        sp["customProxy"] = _proxy(a.proxy)
    if getattr(a, "profile", None):
        sp["profile"] = str(a.profile)
    if getattr(a, "dismiss_popups", None):
        sp["dismissPopups"] = True

    pdf = {}
    if getattr(a, "ocr", None):
        pdf["ocr"] = "auto"  # per-page OCR recovery; +1 credit per recovered page
    if getattr(a, "page_markers", None):
        pdf["includeNumberedPages"] = True  # <!-- page N --> markers in PDF Markdown
    if pdf:
        sp["parsers"] = {"pdf": pdf}

    scroll = getattr(a, "scroll", None)
    if scroll:
        try:
            n = int(scroll)
        except (TypeError, ValueError):
            n = 1
        n = max(1, min(50, n))
        sp["actions"] = [{"type": "scroll", "direction": "down", "amount": "viewport", "maxScrolls": n}]
        NOTES.append("browser action (scroll): paid plans only, 2 credits")
    return sp


def context_search(a):
    t = getattr(a, "type", "web")
    if t == "papers":
        return _scholar_search(a)
    if t == "people":
        return _people_search(a)
    if t == "company":
        return _company_search(a)
    body = {"query": a.query, "numResults": a.num}
    if a.include:
        body["includeDomains"] = a.include
    if a.exclude:
        body["excludeDomains"] = a.exclude
    if a.since:
        body["freshness"] = _freshness(a.since)
    if a.country:
        body["country"] = a.country.upper()
    if a.content == "text":
        body["markdownOptions"] = {"enabled": True, "useMainContentOnly": True}
    elif a.content == "highlights" and not a.fast:
        body["highlightsOptions"] = {"enabled": True, "maxCharacters": 1500}
    r = api("context", "POST", f"{CTX}/web/search", body=body, timeout=a.timeout or 75)
    results = []
    for x in r.get("results") or []:
        hl = x.get("highlights") if isinstance(x.get("highlights"), dict) else {}
        md = x.get("markdown") if isinstance(x.get("markdown"), dict) else {}
        page = ""
        if a.content == "text" and md.get("code", "SUCCESS") == "SUCCESS":
            page = next((md[k] for k in ("data", "markdown", "content", "text") if isinstance(md.get(k), str)), "")
        results.append({"title": x.get("title") or "", "url": x.get("url") or "",
                        "date": x.get("published_at") or x.get("publishedDate") or x.get("date") or "",
                        "extra": x.get("relevance") or "",
                        "snippet": page or snip(hl.get("highlights"), x.get("description"))})
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    return {"results": results, "mode": _credit_mode("highlights" if "highlightsOptions" in body else a.content, r)}


def _scholar_search(a):
    """`ws search -t papers`: POST /scholar/search (arXiv + Europe PMC, passage snippets, full-text links)."""
    q = (a.query or "").strip()
    body = {"query": q[:1000], "limit": max(1, min(int(a.num or 10), 250))}
    frm, to = getattr(a, "since", None), getattr(a, "until", None)
    if frm or to:
        date = {}
        if frm:
            date["from"] = int(frm.timestamp() * 1000)  # Unix milliseconds, inclusive
        if to:
            date["to"] = int(to.timestamp() * 1000)
        body["filterBy"] = {"date": date}
    sort = getattr(a, "sort", None)
    if sort in ("relevance", "date_desc"):
        body["sort"] = sort
    r = api("context", "POST", f"{CTX}/scholar/search", body=body, timeout=a.timeout or 60)
    results = []
    for x in r.get("data") or []:
        results.append({"title": x.get("title") or "", "url": x.get("url") or "",
                        "date": (x.get("published_at") or "")[:10],
                        "extra": x.get("full_text_url") or "",
                        "snippet": x.get("snippet") or ""})
    if not results:
        raise ProviderError("empty", "0 papers")
    return {"results": results, "mode": _credit_mode("scholar", r)}


def _people_search(a):
    """`ws search -t people`: POST /people/search (natural-language or explicit filters)."""
    deep = bool(getattr(a, "deep", None))
    fields = {k: _list(getattr(a, k, None)) for k in
              ("titles", "seniorities", "functions", "skills", "regions", "cities",
               "company_domains", "excluded_company_domains")}
    explicit = bool(getattr(a, "explicit", None)) or any(fields.values())
    ymin, ymax = getattr(a, "years_min", None), getattr(a, "years_max", None)
    countries = _list(getattr(a, "countries", None))
    body = {}
    if explicit:
        body["type"] = "explicit"
        for k, v in fields.items():
            if v:
                body[k] = v[:25]
        if countries:
            body["countries"] = countries[:25]
        if ymin is not None:
            body["years_of_experience_min"] = int(ymin)
        if ymax is not None:
            body["years_of_experience_max"] = int(ymax)
        mode = "explicit"
    else:
        q = (a.query or "").strip()
        limit = 5000 if deep else 500
        if len(q) > limit:
            if not deep:
                raise ProviderError("unsupported", "people search accepts 500 chars; use --deep for up to 5000")
            q = q[:limit]
        body = {"query": q, "mode": "ultra" if deep else "fast"}
        filters = {}
        if countries:
            filters["countries"] = countries
        if ymin is not None:
            filters["years_of_experience_min"] = int(ymin)
        if ymax is not None:
            filters["years_of_experience_max"] = int(ymax)
        if filters:
            body["filters"] = filters
        mode = "people ultra" if deep else "people fast"

    timeout = getattr(a, "timeout", None) or (35 if deep else 30)
    r = api("context", "POST", f"{CTX}/people/search", body=body, timeout=timeout)
    rows = []
    for p in r.get("results") or []:
        loc = p.get("location") or {}
        role = p.get("role") or {}
        comp = role.get("company") or {}
        place = ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country_code")) if x)
        job = " at ".join(x for x in (role.get("title"), comp.get("name")) if x)
        yrs = p.get("years_of_experience")
        bits = [job, place, f"{yrs} yrs experience" if yrs else "",
                ", ".join((p.get("skills") or [])[:3])]
        profiles = [u for u in (p.get("profiles") or []) if u]
        rows.append({"title": p.get("name") or "", "url": profiles[0] if profiles else "",
                     "date": "", "extra": comp.get("domain") or "",
                     "snippet": " · ".join(b for b in bits if b) or p.get("description") or ""})
    n = int(getattr(a, "num", 10) or 10)
    if n > len(rows) and len(rows) >= 10:
        NOTES.append("people search returns up to 10 per page; refine the query for more")
    rows = rows[:n]
    if not rows:
        raise ProviderError("empty", "0 people")
    return {"results": rows, "mode": _credit_mode(mode, r)}


def _company_search(a):
    """`ws search -t company`: POST /company/search (identity, HQ, headcount, funding)."""
    deep = bool(getattr(a, "deep", None))
    q = (a.query or "").strip()[: 5000 if deep else 500]
    body = {"query": q, "mode": "ultra" if deep else "fast"}
    filters = {}
    countries = _list(getattr(a, "countries", None))
    if countries:
        filters["countries"] = countries
    emin, emax = getattr(a, "employees_min", None), getattr(a, "employees_max", None)
    if emin is not None:
        filters["employees_min"] = int(emin)
    if emax is not None:
        filters["employees_max"] = int(emax)
    if filters:
        body["filters"] = filters
    timeout = getattr(a, "timeout", None) or (25 if deep else 15)
    r = api("context", "POST", f"{CTX}/company/search", body=body, timeout=timeout)
    rows = []
    for c in r.get("results") or []:
        hq = c.get("headquarters") or {}
        place = ", ".join(x for x in (hq.get("city"), hq.get("region"), hq.get("country_code")) if x)
        emp = c.get("employees") or {}
        head = (f"{emp['count']} employees" if emp.get("count") else
                f"{emp.get('min')}-{emp.get('max') or '+'} employees" if emp.get("min") else "")
        fund = c.get("funding") or {}
        desc = collapse(c.get("description") or "")
        if len(desc) > 220:
            desc = desc[:219] + "…"
        bits = [desc, "HQ " + place if place else "", head, fund.get("stage") or ""]
        domain = c.get("domain") or ""
        rows.append({"title": c.get("name") or "", "url": "https://" + domain if domain else "",
                     "date": str(c.get("founded_year") or ""), "extra": ", ".join((c.get("industries") or [])[:2]),
                     "snippet": " · ".join(b for b in bits if b)})
    n = int(getattr(a, "num", 10) or 10)
    if n > len(rows) and len(rows) >= 10:
        NOTES.append("company search returns up to 10 per page; refine the query for more")
    rows = rows[:n]
    if not rows:
        raise ProviderError("empty", "0 companies")
    return {"results": rows, "mode": _credit_mode("company ultra" if deep else "company fast", r)}


def context_fetch(url, a):
    body = {"url": url, "formats": {"markdown": True}, "sharedParams": _fetch_shared(a)}
    if a.question:
        body["formats"]["highlights"] = True
        body["highlightsParams"] = {"query": a.question[:2000], "maxCharacters": 6000}
    if a.fresh:
        body["maxAgeMs"] = 0
    if a.wait:
        body["sharedParams"]["waitFor"] = a.wait

    network = getattr(a, "network", None)
    if network:
        patterns = _list(network if not isinstance(network, bool) else getattr(a, "network_urls", None))
        if not patterns:
            raise ProviderError("unsupported", "network capture needs 1-10 URL patterns (a.network)")
        body["formats"]["network"] = True
        body["networkParams"] = {"urls": patterns[:10]}
        NOTES.append("network capture is a live fetch and adds 1 credit")

    if getattr(a, "partial", None):
        ms = int((getattr(a, "timeout", None) or 90) * 1000)
        ms = max(5000, min(300000, ms))  # return-partial requires at least 5 s
        body["timeoutOpts"] = {"milliseconds": ms, "behavior": "return-partial"}
        call_timeout = ms / 1000 + 30
    else:
        call_timeout = a.timeout or 100

    r = api("context", "POST", f"{CTX}/web/scrape", body=body, timeout=call_timeout)
    md = r.get("markdown") or {}
    passages = []
    if a.question:
        hl = r.get("highlights") or {}
        if hl.get("success"):
            passages = texts(hl.get("data"))
    content = md.get("data") if md.get("success") and isinstance(md.get("data"), str) else ""
    net = r.get("network") if isinstance(r.get("network"), dict) else None
    net_data = (net or {}).get("data") or []
    if not content and not passages and not net_data:
        code = md.get("error_code") or (net or {}).get("error_code") or "no markdown"
        raise ProviderError("blocked" if code == "WEBSITE_BLOCKED" else "empty", f"{code}: {md.get('message') or ''}".strip(": "))
    if content and not passages:
        check_content(content)
    if net and net.get("success") is False:
        NOTES.append(f"network capture failed: {net.get('error_code') or ''} {net.get('message') or ''}".strip())
    if r.get("isPartial") and not net_data:
        NOTES.append("partial page: at least one requested output did not finish")
    cache = _cache_note(r)
    out = {"url": r.get("url") or url, "title": (r.get("metadata") or {}).get("title") or "",
           "content": content, "passages": passages, "mode": _credit_mode("markdown", r)}
    if net_data:
        out["network"] = net_data
    if cache:
        out["cache_metadata"] = cache
    return out


def context_answer(a):
    # Answers: 10 credits fast, 100 ultra (the API default); a successful answer is what costs.
    tmpl = schema_to_template(a.schema) if a.schema else {"answer": "", "key_facts": [""]}
    budget = 50000 if a.deep else 30000
    body = {"task": a.question, "mode": "ultra" if a.deep else "fast", "json_format": tmpl,
            "timeoutOpts": {"milliseconds": budget, "behavior": "return-partial"}}
    r = api("context", "POST", f"{CTX}/web/answers", body=body, timeout=a.timeout or budget / 1000 + 30)
    jc = r.get("json_content")
    if not jc:
        raise ProviderError("empty", "no answer")
    ans = jc
    if not a.schema and isinstance(jc, dict):
        facts = [f for f in (jc.get("key_facts") or []) if f]
        ans = (jc.get("answer") or "") + ("\n\nKey facts:\n" + "\n".join(f"- {f}" for f in facts) if facts else "")
    return {"answer": ans, "citations": [{"title": "", "url": s} for s in r.get("sources") or []],
            "partial": bool(r.get("partial"))}


def context_map(a):
    # Map: 1 credit, or 2 when `search` is set (ranked matching costs the extra credit).
    u = urllib.parse.urlsplit(a.url if "://" in a.url else "https://" + a.url)
    params = {"domain": u.hostname, "maxLinks": a.limit, "includeSubdomains": str(a.subdomains).lower()}
    if a.search:
        params["search"] = a.search
    if u.path and u.path.strip("/"):
        params["urlRegex"] = "^https?://" + re.escape(u.hostname or "") + re.escape(u.path.rstrip("/"))
    r = api("context", "GET", f"{CTX}/web/urls", params=params, timeout=a.timeout or 75)
    out = [{"url": x, "title": ""} if isinstance(x, str) else {"url": x.get("url"), "title": x.get("title") or ""}
           for x in r.get("urls") or []]
    out = [x for x in out if x.get("url")]
    if not out:
        raise ProviderError("empty", "0 urls")
    return out


def context_crawl(a):
    body = {"url": a.url, "maxPages": min(500, a.limit), "useMainContentOnly": True}
    if a.depth is not None:
        body["maxDepth"] = a.depth
    if a.include_paths:
        body["urlRegex"] = ".*(?:" + "|".join(a.include_paths) + ").*"
    if a.exclude_paths:
        body["excludeUrlRegex"] = ".*(?:" + "|".join(a.exclude_paths) + ").*"
    r = api("context", "POST", f"{CTX}/web/crawl", body=body, timeout=a.timeout or 150)
    out = []
    for p in r.get("results") or []:
        m = p.get("metadata") or {}
        if m.get("success") is False and not p.get("markdown"):
            continue
        out.append({"url": m.get("finalUrl") or m.get("url") or "", "title": m.get("title") or "",
                    "content": p.get("markdown") or ""})
    if not out:
        raise ProviderError("empty", "0 pages")
    return out


def context_research(a):
    # Answers: 10 credits fast, 100 ultra (the API default). Ultra only on an explicit high-or-above --effort.
    effort = (getattr(a, "effort", None) or "").strip().lower()
    ultra = effort in ("high", "xhigh", "ultra", "max")
    budget = getattr(a, "budget_usd", None)
    if ultra and budget is not None and float(budget) < CTX_ULTRA_USD:
        raise ProviderError("unsupported",
                            f"context research ultra costs about ${CTX_ULTRA_USD:.2f}; raise --budget or lower --effort")
    mode = "ultra" if ultra else "fast"
    NOTES.append(f"context research: {mode} mode costs {100 if ultra else 10} credits")
    tmpl = schema_to_template(a.schema) if a.schema else {"report": "", "key_findings": [""], "open_questions": [""]}
    body = {"task": a.query, "mode": mode, "json_format": tmpl,
            "timeoutOpts": {"milliseconds": 50000, "behavior": "return-partial"}}
    r = api("context", "POST", f"{CTX}/web/answers", body=body, timeout=90)
    if not r.get("json_content"):
        raise ProviderError("empty", "no answer")
    return {"text": None, "structured": r["json_content"], "grounding": r.get("sources"), "partial": r.get("partial")}


def _price_url(raw):
    """Require a public http(s) URL without credentials (the service also rejects non-public targets)."""
    s = str(raw or "").strip()
    if not s:
        raise ProviderError("unsupported", "price needs a public http(s) URL")
    if "://" not in s:
        s = "https://" + s
    try:
        u = urllib.parse.urlsplit(s)
        host = u.hostname
    except ValueError:
        raise ProviderError("unsupported", f"price: invalid URL {raw!r}")
    if u.scheme.lower() not in ("http", "https") or not host:
        raise ProviderError("unsupported", "price needs a public http(s) URL")
    if u.username is not None or u.password is not None:
        raise ProviderError("unsupported", "price URL must not contain credentials")
    if any(c.isspace() for c in s):
        raise ProviderError("unsupported", "price: invalid URL")
    h = host.lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        if h == "localhost" or h.endswith(".localhost") or "." not in h:
            raise ProviderError("unsupported", "price needs a public http(s) URL")
    else:
        if not ip.is_global:
            raise ProviderError("unsupported", "price needs a public http(s) URL")
    return s


def _price_usd(v):
    """A finite numeric USD value; bool, NaN, infinite and non-numeric values are unknown (None)."""
    if isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _price_countries(v):
    """Normalise a list of 2-letter country codes (comma string accepted); reject anything else."""
    if v is None:
        return []
    if isinstance(v, str):
        vals = [x.strip() for x in v.split(",") if x.strip()]
    elif isinstance(v, (list, tuple, set)):
        vals = [str(x).strip() for x in v if str(x).strip()]
    else:
        raise ProviderError("unsupported", "price: countries must be a list of 2-letter codes like us,gb")
    out = []
    for c in vals:
        cc = c.lower()
        if not re.fullmatch(r"[a-z]{2}", cc):
            raise ProviderError("unsupported", f"price: invalid country code {c!r}; use 2-letter codes like us,gb")
        if cc not in out:
            out.append(cc)
    return out


def context_price(a):
    """`ws find price <url>`: price.context.dev keyless geo-pricing comparison, one result per plan.

    Free without CONTEXT_DEV_API_KEY for the default 14 countries (or up to 14 chosen ones). More than 14 countries
    or a fresh (X-No-Cache) comparison sends the key and needs it; a key problem surfaces as its own error kind.
    Cached comparisons can be up to 48 h old and the USD figures use saved approximate FX rates.
    """
    target = _price_url(a.url)
    countries = _price_countries(getattr(a, "countries", None))
    fresh = bool(getattr(a, "fresh", None))
    reasons = []
    if len(countries) > CTX_PRICE_KEYLESS_COUNTRIES:
        reasons.append(f"{len(countries)} countries (keyless allows {CTX_PRICE_KEYLESS_COUNTRIES})")
    if fresh:
        reasons.append("a fresh comparison (X-No-Cache)")
    need_key = bool(reasons)
    if need_key and not has_key("context"):
        raise ProviderError("nokey", "context price needs CONTEXT_DEV_API_KEY for " + " and ".join(reasons))
    if need_key:
        rec = is_paused("context", "price")
        if rec:
            raise ProviderError("exhausted", f"context is paused for credits until {rec['until']}")

    headers = {}
    if countries:
        headers["X-Countries"] = ",".join(countries)
    if fresh:
        headers["X-No-Cache"] = "true"
    params = {"url": target, "format": "json"}
    timeout = getattr(a, "timeout", None) or 90
    if need_key:
        NOTES.append("context price: keyed calls send CONTEXT_DEV_API_KEY; credit use for keyed price calls "
                     "is not documented")
        r = api("context", "GET", CTX_PRICE, params=params, headers=headers, timeout=timeout)
    else:
        try:
            r = http_json("GET", CTX_PRICE, params=params, headers=headers, timeout=timeout)
        except ProviderError as e:
            if e.kind == "exhausted":
                e.keyless = True  # no key was sent: a credit error must not pause the keyed account
            raise

    data = r.get("data") if isinstance(r, dict) else None
    if not isinstance(data, dict):
        raise ProviderError("empty", "price: no comparison data returned")
    verdict = str(data.get("verdict") or "").strip()
    plans = data.get("plans")
    if not isinstance(plans, list) or not plans:
        if verdict == "insufficient_data":
            raise ProviderError("empty", "price: insufficient data (no prices found for this page)")
        raise ProviderError("empty", "price: no plans found on this page")
    page_url = data.get("url") or target
    ranked = []
    any_priced = False
    for idx, p in enumerate(plans):
        if not isinstance(p, dict):
            continue
        prices = p.get("prices") if isinstance(p.get("prices"), dict) else {}
        rows = []
        for cc, x in prices.items():
            if not isinstance(x, dict):
                continue
            usd_num = _price_usd(x.get("usd"))
            local = x.get("formatted") or " ".join(
                str(v) for v in (x.get("amount"), x.get("currency")) if v not in (None, ""))
            if usd_num is None and x.get("amount") in (None, "") and not x.get("formatted"):
                continue  # an entry with no price at all is not a priced row
            rows.append((usd_num, str(cc).lower(), local, x))
        if rows:
            any_priced = True
        rows.sort(key=lambda t: (t[0] is None, t[0] if t[0] is not None else 0.0, t[1]))  # cheapest first, unknown last
        name = str(p.get("plan") or p.get("name") or "").strip() or "(unnamed plan)"
        period = str(p.get("period") or "").strip()
        parts = []
        for usd_num, cc, local, x in rows:
            bit = f"{cc.upper()}: {local}"
            if usd_num is not None:
                bit += f" (USD {usd_num:.2f})"
            parts.append(bit)
        result = {"title": name, "url": page_url, "snippet": " · ".join(parts) or "no local prices"}
        if rows:
            cheapest = rows[0][3]
            if cheapest.get("amount") not in (None, ""):
                result["price"] = cheapest.get("amount")
            if cheapest.get("currency"):
                result["currency"] = cheapest.get("currency")
        extra_bits = [period] if period else []
        if rows and str(p.get("cheapestCountry") or "").strip():
            extra_bits.append("cheapest " + str(p["cheapestCountry"]).lower())
        ratio = p.get("spreadRatio")
        if ratio not in (None, ""):
            extra_bits.append(f"{ratio}x spread")
        if extra_bits:
            result["extra"] = " · ".join(extra_bits)
        ranked.append((rows[0][0] if rows and rows[0][0] is not None else float("inf"), idx, result))
    if not any_priced:
        if verdict == "insufficient_data":
            raise ProviderError("empty", "price: insufficient data (no prices found for this page)")
        raise ProviderError("empty", "price: no prices found on this page")
    ranked.sort(key=lambda t: (t[0], t[1]))
    results = [r for _, _, r in ranked]
    if verdict == "insufficient_data":
        NOTES.append("price: verdict insufficient_data — one country or too few plans cannot be compared; "
                     "showing the prices found")
    NOTES.append("price comparisons can be cached up to 48 h old and USD values are approximate (saved FX rates)")
    return {"results": results, "mode": verdict or "unknown"}


def context_keyless_search(a):
    """Anonymous search via s.context.dev: title/url/description only, rate-limited, never billed."""
    if getattr(a, "type", "web") not in ("web", "news", "papers"):
        raise ProviderError("unsupported", "context keyless search is web-only")
    _keyless_refuse("search", a, ("since", "exclude", "country", "as_of"))
    if getattr(a, "content", None) == "text":
        raise ProviderError("unsupported", "context keyless search returns snippets only; --content text needs a key")
    q = (a.query or "").strip()
    if not q:
        raise ProviderError("empty", "empty query")
    wanted = int(getattr(a, "num", 10) or 10)
    if wanted > 10:
        NOTES.append("context keyless search returns at most 10 results")
    params = {"num": max(1, min(wanted, 10))}  # >10 needs a key
    sites = _list(getattr(a, "include", None))
    if sites:
        params["site"] = sites[:10]
    r = http_json("GET", f"{CTX_KEYLESS_SEARCH}/{urllib.parse.quote_plus(q)}",
                  headers={"Accept": "application/json"}, params=params,
                  timeout=getattr(a, "timeout", None) or 30)
    results = []
    for x in r.get("data") or []:
        if not isinstance(x, dict):
            continue
        results.append({"title": x.get("title") or "", "url": x.get("url") or "", "date": "",
                        "extra": "", "snippet": x.get("description") or ""})
    if not results:
        raise ProviderError("empty", "0 results (keyless)")
    return {"results": results, "mode": "keyless"}


def context_keyless_fetch(url, a):
    """Anonymous single-page read via r.context.dev; Markdown only, no cache-bypass/wait options without a key."""
    _keyless_refuse("fetch", a, ("question", "fresh", "full_page", "wait", "as_of", "max_age_hours", "partial",
                                 "network", "network_urls", "country", "ocr", "page_markers", "proxy", "profile",
                                 "dismiss_popups", "scroll", "include_frames"))
    target = url if "://" in url else "https://" + url
    target = urllib.parse.quote(target, safe=":/?&=%#+,;@~!*'()")
    headers = {"Accept": "application/json", "X-Return-Format": "markdown"}
    inc = _list(getattr(a, "include_selectors", None))
    exc = _list(getattr(a, "exclude_selectors", None))
    if inc:
        headers["X-Target-Selector"] = ", ".join(inc[:50])
    if exc:
        headers["X-Remove-Selector"] = ", ".join(exc[:50])
    timeout = min(300, max(1, int(getattr(a, "timeout", None) or 90)))
    headers["X-Timeout"] = str(timeout)
    r = http_json("GET", f"{CTX_KEYLESS_READ}/{target}", headers=headers, timeout=timeout + 10)
    if r.get("error_code"):
        kind = "blocked" if r.get("error_code") == "WEBSITE_BLOCKED" else "empty"
        raise ProviderError(kind, f"{r.get('error_code')}: {r.get('message') or ''}".strip(": "))
    data = r.get("data") if isinstance(r.get("data"), dict) else {}
    content = data.get("content") if isinstance(data.get("content"), str) else ""
    if not content:
        raise ProviderError("empty", "no content (keyless)")
    check_content(content)
    return {"url": data.get("url") or url, "title": data.get("title") or "", "content": content,
            "passages": [], "mode": "keyless"}


CAPS = {
    "search": context_search,
    "fetch": context_fetch,
    "answer": context_answer,
    "map": context_map,
    "crawl": context_crawl,
    "research": context_research,
    "price": context_price,
}


JOBS = {}


def usage():
    """Credit balance, plan limits and next refill from GET /org/usage (0 credits, needs logs:read)."""
    if not has_key("context"):
        return []
    try:
        r = api("context", "GET", f"{CTX}/org/usage", timeout=20)
    except ProviderError:
        return []
    if not isinstance(r, dict) or not r:
        return []
    lines = []
    plan = r.get("plan") or {}
    if plan:
        limits = []
        if plan.get("concurrent_requests") is not None:
            limits.append(f"{plan['concurrent_requests']} concurrent")
        if plan.get("requests_per_minute") is not None:
            limits.append(f"{plan['requests_per_minute']}/min")
        lines.append("plan: " + str(plan.get("name") or "?") + (" · " + ", ".join(limits) if limits else ""))
    rem = r.get("credits_remaining")
    if rem is not None:
        period = r.get("period") or {}
        used = period.get("credits_used")
        lines.append(f"credits: {rem:,} remaining" + (f" · {used:,} used this period" if used is not None else ""))
    refill = r.get("next_refill") or {}
    if refill:
        lines.append(f"next refill: {refill.get('credits')} credits at {refill.get('at')}")
    return lines


# adapters used instead of the keyed ones when the key is missing or the account is out of credits
KEYLESS = {"search": context_keyless_search, "fetch": context_keyless_fetch, "price": context_price}
