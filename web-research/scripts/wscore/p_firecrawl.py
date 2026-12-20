"""wscore.p_firecrawl: Firecrawl adapters for the everyday `ws` commands.

CAPS maps an op name to its adapter; registry.py builds the per-op tables from it. See reference/ARCHITECTURE.md.
"""


from __future__ import annotations

from .core import *  # noqa: F401,F403


def _fc_tbs(a):
    if not a.since and not a.until:
        return None
    if a.since and a.since_rel and not a.until:
        age = now_utc() - a.since
        if age <= dt.timedelta(hours=1, minutes=1):
            return "qdr:h"
        if age <= dt.timedelta(days=1, minutes=1):
            return "qdr:d"
    lo = (a.since or dt.datetime(1990, 1, 1, tzinfo=dt.timezone.utc)).strftime("%m/%d/%Y")
    hi = (a.until or now_utc()).strftime("%m/%d/%Y")
    return f"cdr:1,cd_min:{lo},cd_max:{hi}"


def _fc_list(v):
    """A repeatable CLI value (list) or a comma-separated string -> list; None stays None."""
    if v is None:
        return None
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return list(v)


def _fc_day(v):
    if not v:
        return None
    return v.strftime("%Y-%m-%d") if isinstance(v, dt.datetime) else str(v)[:10]


def _fc_cost_note(num: int, per10: int = 2, what: str = "search") -> None:
    """Record the credit cost of a search (2 per 10 results, rounded up; 10 for search ZDR)."""
    credits = max(1, (max(1, num) + 9) // 10) * per10
    NOTES.append(f"firecrawl: {what} bills {credits} credits ({num} result{'s' if num != 1 else ''} "
                 f"at {per10} per 10, rounded up)")


def _fc_paper_url(primary_id, paper_id) -> str:
    """A clickable URL for a Research Index record (the API returns ids, not links)."""
    pid = primary_id or ""
    kind, _, ident = pid.partition(":")
    if kind == "arxiv" and ident:
        return f"https://arxiv.org/abs/{ident}"
    if kind == "doi" and ident:
        return f"https://doi.org/{ident}"
    if kind == "pmid" and ident:
        return f"https://pubmed.ncbi.nlm.nih.gov/{ident}/"
    if kind == "pmcid" and ident:
        return f"https://www.ncbi.nlm.nih.gov/pmc/articles/{ident}/"
    return f"https://firecrawl.dev/research/{paper_id}" if paper_id else pid


def _fc_developer(a):
    """Developer Index (B44): POST so the repository and artifact filters can be sent as JSON arrays."""
    body = {"query": a.query, "k": a.num, "passages": 2}
    pairs = [("types", getattr(a, "types", None)), ("repos", getattr(a, "repo", None)),
             ("sources", getattr(a, "sources", None)), ("skills", getattr(a, "skills", None)),
             ("language", getattr(a, "lang_filter", None)),
             ("topic", getattr(a, "topic", None)), ("license", getattr(a, "license", None)),
             ("min_stars", getattr(a, "min_stars", None)), ("max_stars", getattr(a, "max_stars", None)),
             ("archived", getattr(a, "archived", None)), ("fork", getattr(a, "fork", None))]
    for k, v in pairs:
        if k == "archived" or k == "fork":
            if not v:  # argparse store_true defaults to False; omitting the filter means "either"
                continue
        if k in ("types", "repos", "sources"):
            v = _fc_list(v)
        if v is not None and v != "" and v != []:
            body[k] = v
    r = api("firecrawl", "POST", f"{FC}/search/developer", body=body, timeout=a.timeout or 45)
    results = [{"title": x.get("title") or x.get("url") or "", "url": x.get("url") or "",
                "snippet": snip([p.get("text") for p in (x.get("passages") or []) if isinstance(p, dict)]),
                "extra": (x.get("id") or "").split(":")[0]} for x in r.get("results") or []]
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results in developer index")
    _fc_cost_note(a.num, 2, "developer index")
    return {"results": results, "mode": "developer-index"}


def _fc_papers(a):
    """Research Index (C4): free paper records instead of web pages restricted to academic sites."""
    params = {"query": a.query, "k": a.num}
    authors = _fc_list(getattr(a, "authors", None))
    cats = _fc_list(getattr(a, "categories", None))
    if authors:
        params["authors"] = authors
    if cats:
        params["categories"] = cats
    if a.since:
        params["from"] = _fc_day(a.since)
    if a.until:
        params["to"] = _fc_day(a.until)
    sort = getattr(a, "papers_sort", None) or getattr(a, "sort", None)
    if sort in ("relevance", "date_desc"):
        params["sort"] = sort
    r = api("firecrawl", "GET", f"{FC}/search/research/papers", params=params, timeout=a.timeout or 45)
    results = []
    for x in r.get("results") or []:
        pid = x.get("primaryId") or ""
        results.append({"title": x.get("title") or "", "url": _fc_paper_url(pid, x.get("paperId")),
                        "date": x.get("createdDate") or "",
                        "author": ", ".join(str(n) for n in (x.get("authors") or [])),
                        "snippet": x.get("abstract") or "", "extra": pid})
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results in research index")
    NOTES.append("firecrawl: the Research Index is free (100 calls/min, daily cap by plan)")
    return {"results": results, "mode": "research-index (free)"}


def firecrawl_search(a):
    if a.type == "code":
        return _fc_developer(a)
    if a.type == "papers" and getattr(a, "papers_index", False):
        return _fc_papers(a)
    body = {"query": a.query, "limit": a.num}
    if a.type == "news":
        # `limit` is per source type, so asking for web as well would return (and bill) up to 2x `limit`.
        body["sources"] = ["news"]
    if a.type == "papers":
        body["categories"] = ["research"]
    if a.include:
        body["includeDomains"] = a.include
        if a.exclude:
            NOTES.append("firecrawl: includeDomains and excludeDomains cannot be combined; --exclude was dropped")
    elif a.exclude:
        body["excludeDomains"] = a.exclude
    tbs = _fc_tbs(a)
    if tbs:
        body["tbs"] = tbs
    loc = getattr(a, "location", None) or getattr(a, "country", None)
    if loc:
        body["location"] = loc.upper() if len(loc) <= 2 else loc
    if a.content == "none":
        body["highlights"] = False
    if a.content == "text":
        body["scrapeOptions"] = {"formats": ["markdown"], "onlyMainContent": True}
    ent = "zdr" if getattr(a, "zdr", False) else ("anon" if getattr(a, "anon", False) else None)
    if ent:
        body["enterprise"] = [ent]
        if ent == "zdr":
            NOTES.append("firecrawl: enterprise [\"zdr\"] needs ZDR search enabled for the team (403 otherwise)")
    lane = getattr(a, "lane", None)
    if lane and str(lane).strip().lower() != "instant":
        NOTES.append(f"firecrawl: search lane {lane!r} is not offered (ultra can bill up to 20 credits); "
                     "using the default instant lane")
    r = api("firecrawl", "POST", f"{FC}/search", body=body, timeout=a.timeout or (120 if a.content == "text" else 45))
    d = r.get("data") or {}
    if isinstance(d, list):
        items = [(x, True) for x in d]
    elif isinstance(d, dict) and a.type == "news":
        items = ([(x, False) for x in (d.get("news") or [])]
                 + [(x, True) for x in (d.get("web") or [])])
    elif isinstance(d, dict):
        items = [(x, True) for x in (d.get("web") or [])]
    else:
        items = []
    results = []
    seen_urls = set()
    for x, from_web in items:
        if not isinstance(x, dict):
            continue
        meta = x.get("metadata") if isinstance(x.get("metadata"), dict) else {}
        url = x.get("url") or meta.get("sourceURL") or meta.get("url")
        if not isinstance(url, str) or not url:
            continue
        seen_urls.add(norm_url(url))
        body_text = x.get("markdown") if a.content == "text" else None
        if body_text is not None and not isinstance(body_text, str):
            body_text = str(body_text)
        title = x.get("title") or meta.get("title") or ""
        if not isinstance(title, str):
            title = str(title)
        date = x.get("date") or meta.get("publishedTime") or ""
        if not isinstance(date, str):
            date = str(date)
        row = {"title": title, "url": url, "date": date,
               "snippet": body_text or snip(x.get("highlights"), x.get("description"), x.get("snippet"))}
        if from_web:
            row["_web_row"] = True
        results.append(row)
    results = _cap(results, a.num)
    web_count = sum(1 for row in results if row.pop("_web_row", False))
    extras = d.get("additionalResults") if isinstance(d, dict) else None
    if isinstance(extras, list):
        added = 0
        for x in extras:
            if added >= 5:
                break
            if not isinstance(x, dict):
                continue
            url = x.get("url")
            if not isinstance(url, str) or not url:
                continue
            key = norm_url(url)
            if key in seen_urls:
                continue
            seen_urls.add(key)
            title = x.get("title")
            title = "" if title is None else (title if isinstance(title, str) else str(title))
            summary = x.get("summary")
            summary = "" if summary is None else (summary if isinstance(summary, str) else str(summary))
            date = x.get("asOf")
            date = "" if date is None else (date if isinstance(date, str) else str(date))
            raw_kind = x.get("type")
            kind = raw_kind if isinstance(raw_kind, str) and raw_kind else (
                "untyped" if raw_kind in (None, "") else str(raw_kind))
            results.append({"title": title, "url": url, "date": date,
                            "snippet": summary, "extra": f"structured {kind} record"})
            added += 1
    if not results:
        raise ProviderError("empty", "0 results")
    _fc_cost_note(a.num, 10 if ent == "zdr" else 2, "search ZDR" if ent == "zdr" else "search")
    if a.content == "text":
        NOTES.append(f"firecrawl: --content text scrapes each result, adding {web_count} "
                     f"credit{'s' if web_count != 1 else ''}")
    mode = "+".join(body.get("sources", ["web"])) + (" zdr" if ent else "") + (f" {tbs}" if tbs else "")
    return {"results": results, "mode": mode}


def firecrawl_search_images(a):
    """The `images` source of /search: url is the image, extra holds pixel size and the source page."""
    body = {"query": a.query, "sources": ["images"], "limit": a.num}
    if a.include:
        body["includeDomains"] = a.include
    elif a.exclude:
        body["excludeDomains"] = a.exclude
    r = api("firecrawl", "POST", f"{FC}/search", body=body, timeout=a.timeout or 60)
    d = r.get("data") or {}
    items = d.get("images") or [] if isinstance(d, dict) else d
    results = []
    for x in items:
        image_url = x.get("imageUrl") or ""
        url = image_url or x.get("url") or ""
        if not url:
            continue
        w, h = x.get("imageWidth"), x.get("imageHeight")
        size = f"{w}x{h}" if w and h else ""
        extra = " · ".join(p for p in (size, x.get("url") or "") if p and p != url)
        results.append({"title": x.get("title") or "", "url": url, "image_url": image_url,
                        "extra": extra, "snippet": x.get("description") or ""})
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 image results")
    _fc_cost_note(a.num, 2, "image search")
    return {"results": results, "mode": "images"}


def firecrawl_search_law(a):
    """Government & Legal Index (B32): free US statutes, regulations and court opinions."""
    jur = None
    raw_jur = getattr(a, "jurisdiction", None)
    if raw_jur is not None and str(raw_jur).strip():
        jur = str(raw_jur).strip().lower()
        if not re.fullmatch(r"us(?:-[a-z]{2})?", jur):
            raise ProviderError("unsupported", f"firecrawl: the Government Index covers US jurisdictions only "
                                               f"(jurisdiction {raw_jur!r} is not US or US-<2 letters>)")
    body = {"query": a.query, "k": max(1, min(100, a.num)), "sources": ["gov"]}
    if jur:
        body["jurisdiction"] = jur
    if getattr(a, "court", None):
        body["court"] = str(a.court).lower()
    r = api("firecrawl", "POST", f"{FC}/search/gov", body=body, timeout=a.timeout or 60)
    d = r.get("data") or {}
    items = (d.get("gov") or d.get("web") or []) if isinstance(d, dict) else (d or [])
    results = []
    for x in items:
        url = x.get("url") or ""
        if not url:
            continue
        extra = " · ".join(str(x[k]) for k in ("jurisdiction", "court", "courtType") if x.get(k))
        results.append({"title": x.get("title") or "", "url": url, "date": "",
                        "snippet": snip(x.get("description"), x.get("snippet")), "extra": extra})
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results in government index")
    if a.num > 100:
        NOTES.append("firecrawl: the Government Index returns at most 100 results per call")
    NOTES.append("firecrawl: the Government Index is free (300/min, daily cap by plan)")
    return {"results": results, "mode": "gov-index (free)"}


def firecrawl_fetch(url, a):
    formats = ["markdown"]
    q = getattr(a, "question", None)
    if q:
        # One LLM format only: question + highlights together cost 9 credits/page.
        if getattr(a, "answer_only", False):
            formats += [{"type": "question", "question": q}]
            NOTES.append("firecrawl: -q --answer-only uses the question format: 5 credits/page (1 + 4)")
        else:
            formats += [{"type": "highlights", "query": q}]
            NOTES.append("firecrawl: -q uses the highlights format only: 5 credits/page (1 + 4)")
    client_timeout = a.timeout or 100
    body = {"url": url, "formats": formats, "onlyMainContent": not a.full_page,
            "timeout": int(max(10, min(300, client_timeout - 5)) * 1000)}
    if a.fresh:
        body["maxAge"] = 0
    if a.wait:
        body["waitFor"] = a.wait
    proxy = getattr(a, "proxy", None)
    if proxy is True:
        proxy = "enhanced"
    if proxy == "stealth":
        proxy = "enhanced"
    if isinstance(proxy, str) and proxy:
        mode = proxy.strip().lower()
        if mode not in ("basic", "enhanced", "auto"):
            # a.proxy is host:port (context.dev) or a country code (agent); never send either to Firecrawl
            raise ProviderError("unsupported", "firecrawl: proxy accepts basic, enhanced or auto; "
                                               "a host:port or country proxy is for context.dev/agent")
        body["proxy"] = mode
    elif a.stealth:
        body["proxy"] = "enhanced"
    costs = []
    if getattr(a, "zdr", False):
        body["zeroDataRetention"] = True
        costs.append("+1 credit for zero data retention")
    if getattr(a, "lockdown", False):
        body["lockdown"] = True
        costs.append("lockdown is cache-only: 5 credits on a cache hit; a miss returns "
                     "SCRAPE_LOCKDOWN_CACHE_MISS (404) and costs 1")
    if getattr(a, "redact_pii", False):
        body["redactPII"] = True
        costs.append("+4 credits for PII redaction")
    if costs:
        NOTES.append("firecrawl: " + "; ".join(costs))
    r = api("firecrawl", "POST", f"{FC}/scrape", body=body, timeout=client_timeout)
    d = r.get("data") or {}
    meta = d.get("metadata") or {}
    content = d.get("markdown") or ""
    code = meta.get("statusCode")
    if isinstance(code, int) and code >= 400 and len(content.strip()) < 1500:
        raise ProviderError("http", f"target page returned HTTP {code}" + (f" ({meta['error']})" if meta.get("error") else ""))
    answer = d.get("answer") if q else None
    passages = texts(d.get("highlights")) if q else []
    if not answer and not passages:
        check_content(content)
    return {"url": meta.get("url") or meta.get("sourceURL") or url, "title": meta.get("title") or "",
            "content": content, "answer": answer, "passages": passages}


def firecrawl_map(a):
    body = {"url": a.url, "limit": a.limit, "includeSubdomains": a.subdomains}
    if a.search:
        body["search"] = a.search
    r = api("firecrawl", "POST", f"{FC}/map", body=body, timeout=a.timeout or 120)
    out = [{"url": x, "title": ""} if isinstance(x, str) else {"url": x.get("url"), "title": x.get("title") or ""}
           for x in r.get("links") or []]
    out = [x for x in out if x.get("url")]
    if not out:
        raise ProviderError("empty", "0 urls")
    return out


def finish_firecrawl_crawl(job, max_wait):
    st = poll(lambda: api("firecrawl", "GET", f"{FC}/crawl/{job}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed", "cancelled"), max_wait, 4, f"firecrawl-crawl:{job}")
    pages = list(st.get("data") or [])
    nxt, guard = st.get("next"), 0
    while nxt and guard < 50:
        more = api("firecrawl", "GET", nxt, timeout=60)
        pages += more.get("data") or []
        nxt, guard = more.get("next"), guard + 1
    if st.get("status") != "completed" and not pages:
        raise ProviderError("http", f"crawl {st.get('status')}")
    out = []
    for p in pages:
        m = p.get("metadata") or {}
        out.append({"url": m.get("sourceURL") or m.get("url") or "", "title": m.get("title") or "",
                    "content": p.get("markdown") or ""})
    if not out:
        raise ProviderError("empty", "0 pages")
    return out


def firecrawl_crawl(a):
    body = {"url": a.url, "limit": a.limit, "scrapeOptions": {"formats": ["markdown"], "onlyMainContent": True}}
    if a.include_paths:
        body["includePaths"] = a.include_paths
    if a.exclude_paths:
        body["excludePaths"] = a.exclude_paths
    if a.depth is not None:
        body["maxDiscoveryDepth"] = a.depth
    r = api("firecrawl", "POST", f"{FC}/crawl", body=body, timeout=60)
    if not r.get("id"):
        raise ProviderError("http", f"no crawl id returned: {str(r)[:150]}")
    return finish_firecrawl_crawl(r["id"], a.max_wait)


def finish_firecrawl_agent(jid, max_wait):
    st = poll(lambda: api("firecrawl", "GET", f"{FC}/agent/{jid}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed"), max_wait, 5, f"firecrawl-agent:{jid}")
    if st.get("status") == "completed" and st.get("data") not in (None, {}, []):
        return {"result": st.get("data"), "run": jid}
    if st.get("partial"):
        return {"result": st["partial"], "run": jid, "partial": True}
    raise ProviderError("http", f"agent {st.get('status')}: {st.get('error') or st.get('stopReason') or 'no data'}")


def firecrawl_agent_run(prompt, urls, schema, effort, max_wait):
    body = {"prompt": prompt}
    if urls:
        body["urls"] = urls
    if schema:
        body["schema"] = schema
    eff = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high",
           "ultra": "high", "max": "high"}.get((effort or "").lower())
    if eff:
        body["effort"] = eff
    r = api("firecrawl", "POST", f"{FC}/agent", body=body, timeout=60)
    if not r.get("id"):
        raise ProviderError("http", f"could not start agent: {str(r)[:150]}")
    return finish_firecrawl_agent(r["id"], max_wait)


def firecrawl_research(a):
    res = firecrawl_agent_run(a.query, None, a.schema, a.effort, a.max_wait)
    return {"text": None, "structured": res["result"], "run": res["run"], "partial": res.get("partial")}


def firecrawl_agent(url, goal, a):
    """Uniform agent adapter: (url, raw goal, args)."""
    return firecrawl_agent_run(goal, [url], getattr(a, "schema", None), None, a.max_wait)


def firecrawl_interact(url, goal, a):
    """Scrape a page, run one Interact prompt, then stop the session (billing is per browser minute)."""
    body = {"url": url, "formats": ["markdown"]}
    prof = getattr(a, "profile", None)
    if prof:
        body["profile"] = {"name": prof, "saveChanges": True} if isinstance(prof, str) else prof
    r = api("firecrawl", "POST", f"{FC}/scrape", body=body, timeout=a.timeout or 120)
    sid = ((r.get("data") or {}).get("metadata") or {}).get("scrapeId")
    if not sid:
        raise ProviderError("http", f"no scrapeId returned, cannot interact: {str(r)[:150]}")
    NOTES.append("firecrawl: interact bills 7 credits per browser minute with a 1-minute minimum, "
                 "plus 1 credit for the scrape")
    try:
        # The Interact API takes a prompt only: apply a.schema the way the agent adapter does.
        req = {"prompt": _goal_with_schema(goal, getattr(a, "schema", None))[:10000]}
        if getattr(a, "zdr", False):
            req["zeroDataRetention"] = True
            NOTES.append("firecrawl: interact ZDR adds 2 credits per browser minute")
        out = api("firecrawl", "POST", f"{FC}/scrape/{sid}/interact", body=req, timeout=a.timeout or 300)
        if out.get("killed") or out.get("exitCode") not in (None, 0):
            raise ProviderError("http", f"interact exit {out.get('exitCode')}: {str(out.get('stderr'))[:150]}")
        result = out.get("output")
        if result is None:
            result = out.get("result")
        return {"result": result if result is not None else out, "run": sid}
    finally:
        try:
            api("firecrawl", "DELETE", f"{FC}/scrape/{sid}/interact", timeout=60)
        except ProviderError as e:
            NOTES.append(f"firecrawl: could not stop interact session {sid} ({e.kind}: {e.msg[:80]})")


def usage():
    """Remaining team credits from GET /team/credit-usage."""
    try:
        r = api("firecrawl", "GET", f"{FC}/team/credit-usage", timeout=30)
    except ProviderError:
        return []
    d = r.get("data") or {}
    left = d.get("remainingCredits")
    if left is None:
        return []
    plan = d.get("planCredits")
    line = f"firecrawl: {left:,.0f} credits left" + (f" (plan allotment {plan:,.0f})" if isinstance(plan, (int, float)) else "")
    out = [line]
    if d.get("billingPeriodEnd"):
        out.append(f"firecrawl: billing period ends {str(d['billingPeriodEnd'])[:10]}")
    return out


CAPS = {
    "search": firecrawl_search,
    "search_images": firecrawl_search_images,
    "search_law": firecrawl_search_law,
    "fetch": firecrawl_fetch,
    "map": firecrawl_map,
    "crawl": firecrawl_crawl,
    "agent": firecrawl_agent,
    "interact": firecrawl_interact,
    "research": firecrawl_research,
}


# job-handle prefix -> (op, finisher(id, max_wait))
JOBS = {
    "firecrawl-agent": ("agent", finish_firecrawl_agent),
    "firecrawl-crawl": ("crawl", finish_firecrawl_crawl),
}


# adapters used instead of the keyed ones when the key is missing or the account is out of credits
KEYLESS = {}
