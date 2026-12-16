"""wintel.i_context: context.dev adapters for the professional `wi` commands (extraction, enrichment, leads, monitoring...).

CAPS maps a pro op name to its adapter; wintel/registry.py builds the tables. See reference/ARCHITECTURE.md.
"""
from __future__ import annotations

from wscore.core import *  # noqa: F401,F403

CTX_TIMEOUT = 120

JSON_CREDIT_NOTE = "context.dev JSON extraction costs 5 credits (1 scrape + 4 JSON)"


def _as_list(v):
    if isinstance(v, str):
        return [v]
    return list(v) if isinstance(v, (list, tuple)) else [v]


def _looks_domain(s) -> bool:
    s = str(s or "").strip().lower()
    return "." in s and " " not in s and "@" not in s


_COMPANY_SUFFIX = {"inc", "llc", "ltd", "corp", "corporation", "co", "company", "gmbh", "ag", "plc", "sa",
                   "sas", "bv", "nv", "oy", "ab", "spa", "srl", "pty", "group", "holdings", "limited", "kg",
                   "sarl", "kk", "pte"}


def _looks_company_name(s) -> bool:
    """A bare `name` cell like 'Acme Corp' or 'Acme' is a company; 'Jane Doe' is a person."""
    parts = str(s or "").split()
    if len(parts) < 2:
        return bool(parts)
    return parts[-1].strip(".,").lower() in _COMPANY_SUFFIX


def _dict_arg(v, name):
    """`filters` may arrive as a dict or as a JSON string (tests, another command layer)."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except json.JSONDecodeError:
            raise ProviderError("unsupported", f"context {name} must be a JSON object")
    if v and not isinstance(v, dict):
        raise ProviderError("unsupported", f"context {name} must be a JSON object")
    return v or {}


def _int_arg(v, name):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ProviderError("unsupported", f"context {name} must be a whole number, got {v!r}")


def _country_list(v) -> list:
    out = []
    for x in _as_list(v):
        for part in str(x).split(","):
            part = part.strip().upper()
            if part and part not in out:
                out.append(part)
    return out


def _add_countries(sem, v):
    dest = sem.setdefault("countries", [])
    for c in _country_list(v):
        if c not in dest:
            dest.append(c)


def _parse_when(s):
    """parse_when exits the process on bad input; adapters must raise ProviderError instead."""
    try:
        return parse_when(s)
    except SystemExit:
        raise ProviderError("unsupported", f"can't parse date {s!r}; use 24h / 7d / 2024-01-31 or ISO-8601")


def _norm_key(s) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(s or "").strip().lower()).strip("_")


def _join(*parts) -> str:
    return ", ".join(str(p) for p in parts if p not in (None, ""))


def _num(a, default=10, cap=10) -> int:
    try:
        n = int(getattr(a, "num", None) or default)
    except (TypeError, ValueError):
        n = default
    if n > cap:
        NOTES.append(f"context returns at most {cap} results per page; asked for {n}, got one page")
    return max(1, min(n, cap))


def _limit(a, names, default=25, cap=100) -> int:
    """Page size from the first of `names` that is set: `wi monitor` defines --limit (--max-results on create),
    never --num, so list/events must not look only at a.num."""
    for name in names:
        v = getattr(a, name, None)
        if v not in (None, ""):
            try:
                return max(1, min(int(v), cap))
            except (TypeError, ValueError):
                continue
    return default


def _timeout(a, default=CTX_TIMEOUT) -> float:
    return getattr(a, "timeout", None) or default


def _ultra(a) -> bool:
    return bool(getattr(a, "deep", False)) or str(getattr(a, "mode", "") or "").lower() == "ultra"


# ---------------------------------------------------------------- people

_PEOPLE_EXPLICIT = ("titles", "seniorities", "functions", "skills", "countries", "regions", "cities",
                    "company_domains", "excluded_company_domains")

_PEOPLE_SINGULAR = {"title": "titles", "seniority": "seniorities", "function": "functions", "skill": "skills",
                    "city": "cities", "region": "regions", "country": "countries",
                    "company_domain": "company_domains"}


def _people_body(query, filters):
    """Semantic query for a normal search; `/people/search` explicit mode when no query is given."""
    f = {_norm_key(k): v for k, v in _dict_arg(filters, "filters").items() if v not in (None, "", [])}
    if not query:
        explicit, unmapped = {}, []
        for k, v in f.items():
            if k in _PEOPLE_EXPLICIT:
                explicit[k] = _country_list(v) if k == "countries" else _as_list(v)
            elif k in _PEOPLE_SINGULAR:
                explicit[_PEOPLE_SINGULAR[k]] = _as_list(v)
            elif k in ("years_of_experience_min", "years_of_experience_max"):
                explicit[k] = _int_arg(v, k)
            elif k in ("company", "employer") and _looks_domain(v):
                explicit.setdefault("company_domains", []).append(str(v))
            elif k in ("location", "place"):
                val = str(v)
                if re.fullmatch(r"[A-Za-z]{2}", val):
                    explicit.setdefault("countries", []).append(val.upper())
                else:
                    explicit.setdefault("cities", []).append(val)
            else:
                unmapped.append(str(v))
        if explicit and not unmapped:
            NOTES.append("context people: no query, so the search runs in explicit mode")
            return {"type": "explicit", **explicit}
        if unmapped and explicit:
            for vv in explicit.values():
                if isinstance(vv, list):
                    unmapped.extend(str(x) for x in vv)
                else:
                    unmapped.append(str(vv))
            explicit = {}
        if not unmapped:
            raise ProviderError("unsupported", "context people search needs --query or structured --filters")
        query = " ".join(unmapped)
        NOTES.append("context people: no query; the free-text filters became the query")
        sem = {}
        for k, v in f.items():
            if k in ("countries", "country"):
                _add_countries(sem, v)
            elif k in ("years_of_experience_min", "years_of_experience_max"):
                sem[k] = _int_arg(v, k)
        body = {"query": query}
        if sem:
            body["filters"] = sem
        return body

    sem, extra = {}, []
    for k, v in f.items():
        if k in ("countries", "country", "years_of_experience_min", "years_of_experience_max"):
            if k in ("countries", "country"):
                _add_countries(sem, v)
            else:
                sem[k] = _int_arg(v, k)
        elif k in ("location", "place") and re.fullmatch(r"[A-Za-z]{2}", str(v)):
            sem.setdefault("countries", []).append(str(v).upper())
        else:
            extra.append(", ".join(_as_list(v)) if k not in ("company", "employer") else str(v))
    body = {"query": " ".join([query] + extra) if extra else query}
    if extra:
        NOTES.append("context people: title/company/location/seniority filters are folded into the query text")
    if sem:
        body["filters"] = sem
    return body


def _person_record(p: dict) -> dict:
    p = p or {}
    role = p.get("role") or {}
    comp = role.get("company") or {}
    loc = p.get("location") or {}
    profiles = p.get("profiles") or []
    rec = {
        "name": p.get("name"),
        "title": role.get("title"),
        "company": comp.get("name"),
        "domain": comp.get("domain"),
        "location": _join(loc.get("city"), loc.get("region"), loc.get("country_code")),
        "linkedin": next((u for u in profiles if "linkedin." in str(u)), None),
        "email": None,
        "emails": [],
        "phones": [],
        "sources": [u for u in profiles if u],
        "description": p.get("description"),
        "seniority": role.get("seniority"),
        "skills": p.get("skills") or [],
        "schools": p.get("schools") or [],
        "years_of_experience": p.get("years_of_experience"),
        "is_founder": p.get("is_founder"),
    }
    conf = (p.get("match") or {}).get("confidence")
    if conf is not None:
        rec["confidence"] = conf
    return rec


def _person_from_enrich(person: dict, score=None) -> dict:
    person = person or {}
    name = person.get("name") or {}
    role = person.get("current_role") or {}
    org = role.get("organization") or {}
    loc = person.get("location") or {}
    socials = person.get("social_urls") or []
    emails = [person["email"]] if person.get("email") else list(person.get("emails") or [])
    phones = list(person.get("phones") or ([person["phone"]] if person.get("phone") else []))
    rec = {
        "name": name.get("full") or _join(name.get("first"), name.get("last")),
        "title": role.get("title"),
        "company": org.get("name"),
        "domain": org.get("domain"),
        "location": loc.get("display") or _join(loc.get("city"), loc.get("region"), loc.get("country")),
        "linkedin": next((u for u in socials if "linkedin." in str(u)), None),
        "email": emails[0] if emails else None,
        "emails": emails,
        "phones": phones,
        "sources": [u for u in list(socials) + list(person.get("website_urls") or []) if u],
        "description": person.get("bio"),
        "skills": person.get("skills") or [],
    }
    if score is not None:
        try:
            rec["confidence"] = round(float(score) / 100.0, 3)
        except (TypeError, ValueError):
            pass
    return rec


def _person_enrich_clues(linkedin=None, email=None, name=None, company=None, domain=None,
                         location=None, timeout=CTX_TIMEOUT):
    body = {}
    urls = [u for u in _as_list(linkedin) if u] if linkedin else []
    if urls:
        body["social_urls"] = urls[:20]
    if email:
        body["email"] = str(email)
    if isinstance(name, dict):
        if name.get("first") and name.get("last"):
            body["name"] = {"first": name["first"], "last": name["last"]}
    elif name:
        parts = str(name).split()
        if len(parts) >= 2:
            body["name"] = {"first": parts[0], "last": " ".join(parts[1:])}
    if company or domain:
        body["company"] = {}
        if company:
            body["company"]["name"] = str(company)
        if domain:
            body["company"]["domain"] = _domain(str(domain))
    if location:
        body["location"] = {"city": str(location).split(",")[0].strip()}
    if not (urls or email or body.get("name")):
        raise ProviderError("unsupported", "context people enrich needs a linkedin URL, an email, or a full name")
    r = api("context", "POST", f"{CTX}/people/enrich", body=body, timeout=timeout)
    match = r.get("match") or {}
    if match.get("status") != "candidate" or not match.get("person"):
        return None, match.get("score")
    NOTES.append("context.dev People Enrich costs 20 credits per match")
    return _person_from_enrich(match["person"], match.get("score")), match.get("score")


def context_people(a):
    action = str(getattr(a, "action", "search") or "search").lower()
    if action == "search":
        filters = _dict_arg(getattr(a, "filters", None), "filters")
        body = _people_body(getattr(a, "query", None), filters)
        explicit = body.get("type") == "explicit"
        if explicit:
            NOTES.append("context people search costs 10 credits per page with results")
            if _ultra(a):
                NOTES.append("context people: --deep is ignored for exact-filter (explicit) searches")
        elif _ultra(a):
            body["mode"] = "ultra"
            NOTES.append("context people: ultra mode costs 50 credits per page with results")
        else:
            NOTES.append("context people search costs 10 credits per page with results")
        r = api("context", "POST", f"{CTX}/people/search", body=body, timeout=_timeout(a))
        results = r.get("results") or []
        if not results:
            raise ProviderError("empty", "no people matched")
        mode = "people search explicit" if explicit else (
            "people search " + ("ultra" if _ultra(a) else "fast"))
        return {"records": [_person_record(p) for p in results[: _num(a, 10, 10)]], "mode": mode}
    if action == "enrich":
        name = getattr(a, "name", None)
        rec, _score = _person_enrich_clues(
            linkedin=getattr(a, "linkedin_url", None) or getattr(a, "linkedin", None),
            email=getattr(a, "email", None),
            name=name,
            company=getattr(a, "company", None),
            domain=getattr(a, "domain", None),
            timeout=_timeout(a),
        )
        if not rec:
            NOTES.append("context people enrich: no candidate matched the clues")
            raise ProviderError("empty", "no candidate matched the clues")
        return {"records": [rec], "mode": "people enrich"}
    raise ProviderError("unsupported", f"people action {action!r} is not supported")


# ---------------------------------------------------------------- company

def _company_record(c: dict) -> dict:
    c = c or {}
    hq = c.get("headquarters") or {}
    emp = c.get("employees") or {}
    socials = {k: v for k, v in (c.get("socials") or {}).items() if v}
    industries = c.get("industries")
    if isinstance(industries, list):
        industry = industries[0] if industries else None
    elif isinstance(industries, dict):
        vals = industries.get("eic") or industries.get("industries") or []
        industry = vals[0] if isinstance(vals, list) and vals else (vals or None)
    else:
        industry = industries
    employees = emp.get("count")
    if employees is None and (emp.get("min") is not None or emp.get("max") is not None):
        employees = f"{emp.get('min') or 0} to {emp.get('max') or '+'}"
    rec = {
        "name": c.get("name"),
        "domain": c.get("domain"),
        "description": c.get("description"),
        "industry": industry,
        "hq": {"country": hq.get("country_code"), "city": hq.get("city"), "region": hq.get("region")},
        "employees": employees,
        "founded": c.get("founded_year"),
        "revenue": c.get("revenue"),
        "funding": c.get("funding"),
        "socials": socials,
        "emails": [],
        "phones": [],
        "tech": [],
        "sources": [f"https://{c['domain']}"] if c.get("domain") else [],
        "organization_type": c.get("organization_type"),
        "operating_status": c.get("operating_status"),
        "stock_symbols": c.get("stock_symbols") or [],
    }
    return rec


def _company_body(query, filters):
    if not query:
        raise ProviderError("unsupported", "company search needs --query")
    f = {_norm_key(k): v for k, v in _dict_arg(filters, "filters").items() if v not in (None, "", [])}
    sem, extra = {}, []
    for k, v in f.items():
        if k == "countries" or k == "country":
            _add_countries(sem, v)
        elif k in ("employees_min", "min_employees"):
            sem["employees_min"] = _int_arg(v, k)
        elif k in ("employees_max", "max_employees"):
            sem["employees_max"] = _int_arg(v, k)
        else:
            extra.append(str(v))
    body = {"query": " ".join([query] + extra) if extra else query}
    if extra:
        NOTES.append("context company: unsupported filters are folded into the query text")
    if sem:
        body["filters"] = sem
    return body


def _brand_company(b: dict) -> dict:
    b = b or {}
    addr = b.get("address") or {}
    emp = b.get("employees") or {}
    socials = b.get("socials") or []
    if isinstance(socials, dict):
        social = {k: v for k, v in socials.items() if v}
    else:
        social = {s.get("type"): s.get("url") for s in socials if isinstance(s, dict) and s.get("url")}
    industries = b.get("industries") or {}
    if isinstance(industries, dict):
        vals = industries.get("eic") or industries.get("industries") or []
        industry = vals[0] if isinstance(vals, list) and vals else None
    elif isinstance(industries, list):
        industry = industries[0] if industries else None
    else:
        industry = industries or None
    emails = list(b.get("emails") or [])
    if b.get("email"):
        emails.insert(0, b["email"])
    phones = list(b.get("phones") or [])
    if b.get("phone"):
        phones.insert(0, b["phone"])
    employees = emp.get("count")
    if employees is None and (emp.get("min") is not None or emp.get("max") is not None):
        employees = f"{emp.get('min') or 0} to {emp.get('max') or '+'}"
    if employees is None:
        employees = emp.get("exact") or emp.get("range")
    domain = b.get("domain")
    rec = {
        "name": b.get("title") or b.get("name"),
        "domain": domain,
        "description": b.get("description"),
        "industry": industry,
        "hq": {"country": addr.get("country_code") or addr.get("country"), "city": addr.get("city"),
               "region": addr.get("state_province") or addr.get("state_code")},
        "employees": employees,
        "founded": b.get("founded_year") or b.get("founded"),
        "revenue": b.get("revenue"),
        "funding": b.get("funding"),
        "socials": social,
        "emails": list(dict.fromkeys(emails)),
        "email": emails[0] if emails else None,
        "phones": list(dict.fromkeys(phones)),
        "tech": list(b.get("technologies") or []),
        "sources": [f"https://{domain}"] if domain else [],
        "slogan": b.get("slogan"),
        "logo": next((l.get("url") for l in (b.get("logos") or []) if l.get("url")), None),
        "colors": [c.get("hex") for c in (b.get("colors") or []) if c.get("hex")],
        "stock": b.get("stock"),
    }
    return rec


def _company_enrich_clues(domain=None, name=None, email=None, timeout=CTX_TIMEOUT):
    if domain:
        body = {"type": "by_domain", "domain": _domain(domain)}
    elif email:
        body = {"type": "by_email", "email": str(email)}
    elif name:
        body = {"type": "by_name", "name": str(name)[:30]}
    else:
        raise ProviderError("unsupported", "context company enrich needs a domain, name or email")
    body["timeoutOpts"] = {"milliseconds": 60000, "behavior": "return-partial"}
    r = api("context", "POST", f"{CTX}/brand/retrieve", body=body, timeout=max(float(timeout), 90))
    b = r.get("brand") or {k: v for k, v in r.items() if k not in ("status", "code", "partial", "request_id", "key_metadata")}
    if not b:
        raise ProviderError("empty", "no company/brand data")
    NOTES.append("context.dev brand retrieval costs 10 credits per successful lookup")
    return _brand_company(b)


def context_company(a):
    action = str(getattr(a, "action", "search") or "search").lower()
    if action == "search":
        query = getattr(a, "query", None)
        body = _company_body(query, getattr(a, "filters", None) or {})
        if _ultra(a):
            body["mode"] = "ultra"
            NOTES.append("context company: ultra mode costs 10 credits per page with results")
        else:
            NOTES.append("context company search costs 2 credits per page with results")
        r = api("context", "POST", f"{CTX}/company/search", body=body, timeout=_timeout(a, 130))
        results = (r.get("results") or [])[: _num(a)]
        if not results:
            raise ProviderError("empty", "no companies matched")
        return {"records": [_company_record(c) for c in results],
                "mode": "company search " + ("ultra" if _ultra(a) else "fast")}
    if action == "enrich":
        if not (getattr(a, "domain", None) or getattr(a, "name", None) or getattr(a, "email", None)):
            raise ProviderError("unsupported", "company enrich needs --domain, --name or --email")
        rec = _company_enrich_clues(
            domain=getattr(a, "domain", None),
            name=getattr(a, "name", None),
            email=getattr(a, "email", None),
            timeout=_timeout(a, 90),
        )
        return {"records": [rec], "mode": "company enrich (brand)"}
    raise ProviderError("unsupported", f"company action {action!r} is not supported")


# ---------------------------------------------------------------- scholar

_DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")


def _scholar_doi(*vals):
    for v in vals:
        m = _DOI_RE.search(str(v or ""))
        if m:
            return m.group(0).rstrip(".,;)")
    return None


def _paper_query(ident: str) -> str:
    s = ident.strip()
    low = s.lower()
    if low.startswith(("doi:", "arxiv:", "pmid:", "pmcid:")):
        return s
    if s.startswith("10."):
        return "doi:" + s
    if re.fullmatch(r"\d{6,9}", s):
        return "pmid:" + s
    if re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", s):
        return "arxiv:" + s
    return s


def _scholar_record(d: dict) -> dict:
    d = d or {}
    published = d.get("published_at") or ""
    year = None
    if re.match(r"^\d{4}", published):
        try:
            year = int(published[:4])
        except ValueError:
            year = None
    return {
        "title": d.get("title"),
        "authors": [],
        "year": year,
        "venue": "",
        "citations": None,
        "abstract": d.get("snippet") or "",
        "url": d.get("url"),
        "pdf_url": d.get("full_text_url"),
        "doi": _scholar_doi(d.get("id"), d.get("url"), d.get("full_text_url")),
        "snippet": d.get("snippet") or "",
        "id": d.get("id"),
        "published_at": d.get("published_at"),
        "full_text_format": d.get("full_text_format"),
    }


def _date_ms(s, end_of_day=False):
    if isinstance(s, dt.datetime):
        d = s if s.tzinfo else s.replace(tzinfo=dt.timezone.utc)
    else:
        d = _parse_when(s)
        if d and end_of_day and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(s).strip()):
            d = d + dt.timedelta(days=1) - dt.timedelta(milliseconds=1)
    return int(d.timestamp() * 1000) if d else None


def _when_iso(s):
    if isinstance(s, dt.datetime):
        return iso_s(s if s.tzinfo else s.replace(tzinfo=dt.timezone.utc))
    d = _parse_when(s)
    return iso_s(d) if d else None


def context_scholar(a):
    query = str(getattr(a, "query", "") or "").strip()
    if not query:
        raise ProviderError("unsupported", "scholar search needs --query")
    authors = getattr(a, "authors", None)
    if authors:
        query = f"{query} {', '.join(_as_list(authors))}"
        NOTES.append("context scholar has no author filter; author names were added to the query text")
    body = {"query": query[:1000], "limit": _num(a, 10, 250)}
    sort = str(getattr(a, "sort", "") or "").lower()
    if sort:
        if sort in ("relevance", "date_desc", "newest", "date"):
            body["sort"] = "date_desc" if sort in ("newest", "date") else sort
        else:
            NOTES.append(f"context scholar: sort {sort!r} is unknown; using relevance")
    date = {}
    if getattr(a, "since", None):
        ms = _date_ms(a.since)
        if ms is not None:
            date["from"] = ms
    if getattr(a, "until", None):
        ms = _date_ms(a.until, end_of_day=True)
        if ms is not None:
            date["to"] = ms
    if date:
        body["filterBy"] = {"date": date}
    r = api("context", "POST", f"{CTX}/scholar/search", body=body, timeout=_timeout(a))
    data = r.get("data") or []
    if not data:
        raise ProviderError("empty", "no papers matched")
    NOTES.append("context scholar costs 1 credit per 10 papers")
    return {"results": [_scholar_record(d) for d in data],
            "mode": "scholar " + body.get("sort", "relevance")}


def _scrape_markdown(url, a, timeout):
    body = {"url": url, "formats": {"markdown": True}, "sharedParams": {"mainContentOnly": True}}
    r = api("context", "POST", f"{CTX}/web/scrape", body=body, timeout=timeout)
    md = r.get("markdown") or {}
    content = md.get("data") or ""
    code = md.get("error_code")
    if not md.get("success") or not str(content).strip():
        raise ProviderError("blocked" if code == "WEBSITE_BLOCKED" else "empty",
                            f"{code or 'empty markdown'}: {md.get('message') or ''}".strip(": "))
    NOTES.append("context.dev scrape costs 1 credit")
    return (r.get("metadata") or {}).get("title") or r.get("title") or "", content


def context_scholar_read(identifier, a):
    ident = str(identifier or "").strip()
    if not ident:
        raise ProviderError("unsupported", "scholar_read needs a DOI, arXiv id, PMID or URL")
    if ident.startswith(("http://", "https://")):
        title, content = _scrape_markdown(ident, a, _timeout(a))
        return {"title": title, "content": content}
    body = {"query": _paper_query(ident)[:1000], "limit": 1}
    r = api("context", "POST", f"{CTX}/scholar/search", body=body, timeout=_timeout(a))
    data = r.get("data") or []
    if not data:
        raise ProviderError("empty", f"no paper found for {ident}")
    d = data[0]
    passages = [d["snippet"]] if d.get("snippet") else []
    full = d.get("full_text_url")
    if full:
        title, content = _scrape_markdown(full, a, _timeout(a))
        out = {"title": d.get("title") or title, "content": content}
    else:
        out = {"title": d.get("title") or "", "content": d.get("snippet") or ""}
    if passages:
        out["passages"] = passages
    return out


# ---------------------------------------------------------------- monitors

_UNIT = {"m": "minutes", "min": "minutes", "mins": "minutes", "minute": "minutes", "minutes": "minutes",
         "h": "hours", "hr": "hours", "hrs": "hours", "hour": "hours", "hours": "hours",
         "d": "days", "day": "days", "days": "days", "w": "weeks", "week": "weeks", "weeks": "weeks"}


def _schedule(s):
    """Plain words or a short interval ('6h', 'daily', 'every 2 days') -> the API interval shape."""
    if not s:
        return None
    t = re.sub(r"\s+", " ", str(s).strip().lower()).removeprefix("every ").strip()
    named = {"hourly": (1, "hours"), "daily": (1, "days"), "weekly": (1, "weeks"), "monthly": (30, "days")}
    if t in named:
        n, unit = named[t]
    else:
        m = re.fullmatch(r"(\d+)\s*([a-z]+)", t)
        if not m or m.group(2) not in _UNIT:
            raise ProviderError("unsupported", f"can't map schedule {s!r} to a context interval; use 6h, 2d or daily")
        n, unit = int(m.group(1)), _UNIT[m.group(2)]
    if unit == "weeks":
        n, unit = n * 7, "days"
    if unit == "minutes" and n < 10:
        raise ProviderError("unsupported", "context monitor intervals must be at least 10 minutes")
    if unit == "days" and n > 365:
        raise ProviderError("unsupported", "context monitor intervals cannot exceed one year")
    return {"type": "interval", "frequency": n, "unit": unit}


def _monitor_record(m: dict) -> dict:
    m = m or {}
    return {
        "id": m.get("id"),
        "status": m.get("status"),
        "target": m.get("target"),
        "schedule": m.get("schedule"),
        "events": m.get("events") or [],
        "name": m.get("name"),
        "change_detection": m.get("change_detection"),
        "webhook": m.get("webhook"),
        "last_run_at": m.get("last_run_at"),
        "last_change_at": m.get("last_change_at"),
        "next_run_at": m.get("next_run_at"),
        "initial_run_id": m.get("initial_run_id"),
    }


def _event_record(c: dict) -> dict:
    c = c or {}
    return {
        "id": c.get("id"),
        "title": c.get("title"),
        "summary": c.get("summary"),
        "url": c.get("url"),
        "detected_at": c.get("detected_at"),
        "diff": c.get("diff"),
        "confidence": c.get("confidence"),
        "importance": c.get("importance"),
        "added_urls": c.get("added_urls") or [],
        "removed_urls": c.get("removed_urls") or [],
    }


def _monitor_create(a):
    target = getattr(a, "target", None) or getattr(a, "query", None)
    if not target:
        raise ProviderError("unsupported", "monitor create needs --target (a URL or a search query)")
    target = str(target)
    goal = getattr(a, "goal", None)
    if target.startswith(("http://", "https://")):
        tgt = {"type": "page", "url": target}
        if goal:
            tgt["instructions"] = str(goal)[:2000]
        detection = {"type": "semantic" if goal else "exact"}
    else:
        tgt = {"type": "search", "query": target[:500]}
        if goal:
            tgt["instructions"] = str(goal)[:2000]
        detection = {"type": "semantic" if goal else "exact"}
    body = {"name": str(getattr(a, "name", None) or f"monitor {target[:80]}")[:200], "target": tgt,
            "change_detection": detection}
    sched = _schedule(getattr(a, "schedule", None))
    if sched:
        body["schedule"] = sched
    if getattr(a, "webhook", None):
        body["webhook"] = {"url": str(a.webhook)}
    NOTES.append("context monitors bill 1 credit per page/sitemap run, 2 for a search run, 10 for an extract run")
    r = api("context", "POST", f"{CTX}/monitors", body=body, timeout=_timeout(a))
    return _monitor_record(r)


def _monitor_list(a):
    params = {}
    for src, dst in (("query", "q"), ("status", "status"), ("target_type", "target_type"),
                     ("cursor", "cursor"), ("tags", "tags")):
        v = getattr(a, src, None)
        if v not in (None, "", []):
            params[dst] = v
    if getattr(a, "limit", None) not in (None, "") or getattr(a, "num", None) not in (None, ""):
        params["limit"] = _limit(a, ("limit", "num"), 25, 100)
    r = api("context", "GET", f"{CTX}/monitors", params=params or None, timeout=_timeout(a))
    return [_monitor_record(m) for m in (r.get("data") or [])]


_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")


def _need_id(a):
    ident = getattr(a, "id", None)
    if not ident:
        raise ProviderError("unsupported", "monitor action needs --id")
    ident = str(ident)
    if not _ID_RE.fullmatch(ident):
        raise ProviderError("unsupported", f"invalid monitor id {ident!r}: use letters, digits, _ . : -")
    return urllib.parse.quote(ident, safe=":._-")


def context_monitor(action, a):
    act = str(action or "").strip().lower()
    if act == "create":
        return _monitor_create(a)
    if act == "list":
        return _monitor_list(a)
    if act == "get":
        r = api("context", "GET", f"{CTX}/monitors/{_need_id(a)}", timeout=_timeout(a))
        return _monitor_record(r)
    if act == "delete":
        r = api("context", "DELETE", f"{CTX}/monitors/{_need_id(a)}", timeout=_timeout(a))
        return {"id": r.get("id") or getattr(a, "id", None), "status": "deleted",
                "target": None, "schedule": None, "events": [], "deleted": bool(r.get("deleted", True))}
    if act == "events":
        params = {}
        if getattr(a, "since", None):
            d = _when_iso(a.since)
            if d:
                params["since"] = d
        if getattr(a, "until", None):
            d = _when_iso(a.until)
            if d:
                params["until"] = d
        if getattr(a, "limit", None) not in (None, "") or getattr(a, "num", None) not in (None, ""):
            params["limit"] = _limit(a, ("limit", "num"), 25, 100)
        r = api("context", "GET", f"{CTX}/monitors/{_need_id(a)}/changes", params=params or None,
                timeout=_timeout(a))
        return {"id": getattr(a, "id", None), "status": "ok", "target": None, "schedule": None,
                "events": [_event_record(c) for c in (r.get("data") or [])]}
    if act == "run":
        r = api("context", "POST", f"{CTX}/monitors/{_need_id(a)}/run", timeout=_timeout(a))
        return {"id": r.get("monitor_id") or getattr(a, "id", None), "status": "queued",
                "target": None, "schedule": None, "events": [], "run_id": r.get("run_id"),
                "queued": bool(r.get("queued", True))}
    raise ProviderError("unsupported", f"monitor action {action!r} is not supported")


# ---------------------------------------------------------------- extract / brand

def context_extract(url, a):
    schema = getattr(a, "schema", None)
    prompt = getattr(a, "prompt", None)
    if not schema and not prompt:
        raise ProviderError("unsupported", "context.dev extraction needs --schema and/or --prompt")
    if not schema:
        schema = {"type": "object", "additionalProperties": True}
        NOTES.append("context extract: no --schema, so a permissive object schema is used with the prompt as instructions")
    body = {"url": url, "formats": {"json": True}, "jsonParams": {"schema": schema}}
    if prompt:
        body["jsonParams"]["instructions"] = str(prompt)[:2000]
    NOTES.append(JSON_CREDIT_NOTE)
    r = api("context", "POST", f"{CTX}/web/scrape", body=body, timeout=_timeout(a))
    j = r.get("json") or {}
    if not j.get("success") or j.get("data") in (None, {}, []):
        raise ProviderError("empty", f"{j.get('error_code') or 'nothing extracted'}: {j.get('message') or ''}".strip(": "))
    if j.get("isTruncated"):
        NOTES.append("context extract: the page did not fit the JSON extraction budget; data is truncated")
    return j.get("data")


def context_brand(a):
    if getattr(a, "email", None):
        body = {"type": "by_email", "email": str(a.email)}
    elif getattr(a, "name", None):
        body = {"type": "by_name", "name": str(a.name)[:30]}
    elif getattr(a, "ticker", None):
        body = {"type": "by_ticker", "ticker": str(a.ticker)}
    elif getattr(a, "domain", None):
        body = {"type": "by_domain", "domain": _domain(a.domain)}
    else:
        raise ProviderError("unsupported", "brand needs a domain, name, email or ticker")
    body["timeoutOpts"] = {"milliseconds": 60000, "behavior": "return-partial"}
    NOTES.append("context.dev brand retrieval costs 10 credits per successful lookup")
    r = api("context", "POST", f"{CTX}/brand/retrieve", body=body, timeout=_timeout(a, 90))
    b = r.get("brand") or {k: v for k, v in r.items() if k not in ("status", "code", "partial", "request_id", "key_metadata")}
    if not b:
        raise ProviderError("empty", "no brand data")
    if r.get("partial"):
        NOTES.append("context brand: deadline hit; the response is partial")
    return b


# ---------------------------------------------------------------- enrich (one row)

_ALIASES = {
    "person": ("name",), "person_name": ("name",), "full_name": ("name",),
    "job_title": ("title",), "role": ("title",), "position": ("title",),
    "company": ("company", "name"), "company_name": ("company", "name"),
    "organization": ("company", "name"), "employer": ("company", "name"),
    "company_domain": ("domain",), "website": ("domain",), "homepage": ("domain",),
    "linkedin_url": ("linkedin",), "linkedin_profile": ("linkedin",),
    "email_address": ("email",), "work_email": ("email",),
    "phone": ("phones",), "phone_number": ("phones",), "phone_numbers": ("phones",),
    "headcount": ("employees",), "employee_count": ("employees",),
    "founded_year": ("founded",), "year_founded": ("founded",),
    "industries": ("industry",), "industry_name": ("industry",),
    "hq_country": ("hq.country",), "hq_city": ("hq.city",), "headquarters": ("hq",),
    "description": ("description",), "bio": ("description",), "about": ("description",),
}


def _row_get(row, *keys):
    lower = {_norm_key(k): v for k, v in (row or {}).items()}
    for k in keys:
        v = lower.get(_norm_key(k))
        if v not in (None, "", []):
            return v
    return None


def _col_value(col, records):
    name = _norm_key(col.get("name") if isinstance(col, dict) else col)
    targets = _ALIASES.get(name, (name,))
    for rec in records:
        if not rec:
            continue
        for target in targets:
            if "." in target:
                head, tail = target.split(".", 1)
                val = (rec.get(head) or {}).get(tail) if isinstance(rec.get(head), dict) else None
            else:
                val = rec.get(target)
            if val not in (None, "", [], {}):
                return val
    return None


def context_enrich(row, columns, a):
    row = row or {}
    if isinstance(columns, str):
        columns = [c.strip() for c in columns.split(",") if c.strip()]
    linkedin = _row_get(row, "linkedin_url", "linkedin", "profile_url", "social_url")
    email = _row_get(row, "email", "work_email", "email_address")
    domain = _row_get(row, "domain", "company_domain", "website", "url")
    company_name = _row_get(row, "company", "company_name", "organization", "employer")
    person_name = _row_get(row, "person", "person_name", "full_name")
    first = _row_get(row, "first_name", "first")
    last = _row_get(row, "last_name", "last")
    if first and last and not person_name:
        person_name = f"{first} {last}"
    name_value = _row_get(row, "name")
    if not person_name and name_value:
        if linkedin or email or company_name or not _looks_company_name(name_value):
            person_name = name_value
        else:
            company_name = name_value
            NOTES.append("context enrich: the row's name looks like a company; used for the company lookup")
    if not any((linkedin, email, domain, company_name, person_name)):
        raise ProviderError("unsupported", "no enrichable clue in the row (domain, email, linkedin or name)")

    person, company, score, errors = None, None, None, []
    want_person = bool(linkedin or email or person_name)
    want_company = bool(domain or company_name or (email and not want_person))
    if want_person:
        try:
            person, score = _person_enrich_clues(linkedin=linkedin, email=email, name=person_name,
                                                 company=company_name, domain=domain,
                                                 timeout=_timeout(a))
        except ProviderError as e:
            errors.append(e)
    if want_company:
        # The person's email is not a company clue; prefer a domain or the company name.
        company_email = email if (email and not domain and not company_name and not want_person) else None
        try:
            company = _company_enrich_clues(domain=domain, name=company_name, email=company_email,
                                            timeout=_timeout(a) if a is not None else CTX_TIMEOUT)
        except ProviderError as e:
            errors.append(e)
    if not person and not company:
        raise errors[-1] if errors else ProviderError("empty", "nothing enriched")
    if errors:
        NOTES.append(f"context enrich: skipped {errors[0].kind}: {errors[0].msg[:120]}")

    records = [r for r in (person, company) if r]
    out = {}
    for col in columns or []:
        name = col.get("name") if isinstance(col, dict) else str(col)
        out[name] = _col_value(col, records)
    sources = list(dict.fromkeys((person or {}).get("sources", []) + (company or {}).get("sources", [])))
    if sources:
        out["_sources"] = sources
    if score is not None:
        try:
            out["_confidence"] = round(float(score) / 100.0, 3)
        except (TypeError, ValueError):
            pass
    NOTES.append("context enrich uses People Enrich (20 credits per match) and Brand (10 credits)")
    return out


CAPS = {
    "extract": context_extract,
    "brand": context_brand,
    "people": context_people,
    "company": context_company,
    "scholar": context_scholar,
    "scholar_read": context_scholar_read,
    "monitor": context_monitor,
    "enrich": context_enrich,
}

JOBS = {}  # job-handle prefix -> (op, finisher(id, max_wait))
