"""wintel.i_firecrawl: Firecrawl adapters for the professional `wi` commands (extraction, enrichment, leads, monitoring...).

CAPS maps a pro op name to its adapter; wintel/registry.py builds the tables. See reference/ARCHITECTURE.md.
"""
from __future__ import annotations

import math
import mimetypes
import uuid

from wscore.core import *  # noqa: F401,F403


# ---------------------------------------------------------------- helpers

def _fc_auth() -> dict:
    key = cfg(KEY_VARS["firecrawl"])
    if not key:
        raise ProviderError("nokey", f"{KEY_VARS['firecrawl']} is not set in .env")
    return {"Authorization": f"Bearer {key}"}


def _num(v, default=None):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _max_wait(a, default):
    """a.max_wait in seconds; 0 is a real value (check once, then hand back a job handle)."""
    value = getattr(a, "max_wait", None)
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_list(v) -> list:
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def _day(s):
    """'24h', '2020-01-01' or '2020' -> YYYY-MM-DD for the research index filters."""
    if not s:
        return None
    s = str(s).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    if re.match(r"^\d{4}$", s):
        return f"{s}-01-01"
    try:
        d = parse_when(s)
    except SystemExit:
        raise ProviderError("unsupported", f"can't parse date {s!r}: use 24h / 7d / 2w / 3m / 1y or YYYY-MM-DD")
    return d.strftime("%Y-%m-%d") if d else None


def _first(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def _urls(*vals) -> list:
    out = []
    for v in vals:
        if isinstance(v, str) and v.startswith("http"):
            out.append(v)
        elif isinstance(v, (list, tuple)):
            out += [x for x in v if isinstance(x, str) and x.startswith("http")]
        elif isinstance(v, dict):
            out += [x for x in v.values() if isinstance(x, str) and x.startswith("http")]
    return list(dict.fromkeys(out))


_LIST_KEYS = ("people", "persons", "companies", "organizations", "results", "records", "profiles",
              "items", "entities", "rows", "data")


def _payload_list(d) -> list:
    """Find the record array inside an Alexandria tool result of unknown shape."""
    if isinstance(d, list):
        return d
    if not isinstance(d, dict):
        return []
    for k in _LIST_KEYS:
        v = d.get(k)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            for kk in _LIST_KEYS:
                vv = v.get(kk)
                if isinstance(vv, list):
                    return vv
    if any(k in d for k in ("name", "title", "domain", "email", "linkedin_url")):
        return [d]
    # Tools are free to name their array anything ({"studies": [...], "totalCount": 1}):
    # fall back to the first list-valued field, then treat a lone record object as one result.
    for v in d.values():
        if isinstance(v, list):
            return v
    return [d] if d else []


# ---------------------------------------------------------------- extract / brand

# Firecrawl provider-routed URLs (https://docs.firecrawl.dev/billing#provider-routed-urls): third-party providers
# answer these URLs and bill their published credits in place of the 1-credit scrape base. Values are the
# documented upper bounds (Data Legion premium for LinkedIn, fallback provider for Instagram, transcript for TikTok).
FC_JSON_SURCHARGE_CREDITS = 4  # json format still adds 4 credits on routed URLs

_FC_ROUTED_CREDITS = {"linkedin_profile": 40, "linkedin_company": 40, "linkedin_post": 2,
                      "instagram": 21, "tiktok": 30, "x": 5}


def _host_is(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def firecrawl_routed_url(url):
    """(label, upper_bound_credits) when Firecrawl answers `url` through a provider-routed path, else None."""
    raw = str(url or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None
    path = (parts.path or "").lower()
    if _host_is(host, "linkedin.com"):
        if path.startswith("/in/"):
            return "LinkedIn profile", _FC_ROUTED_CREDITS["linkedin_profile"]
        if path.startswith("/company/"):
            return "LinkedIn company page", _FC_ROUTED_CREDITS["linkedin_company"]
        if path.startswith(("/posts/", "/pulse/", "/feed/update/")):
            return "LinkedIn post", _FC_ROUTED_CREDITS["linkedin_post"]
        return None
    if _host_is(host, "instagram.com"):
        return "Instagram", _FC_ROUTED_CREDITS["instagram"]
    if _host_is(host, "tiktok.com"):
        return "TikTok video", _FC_ROUTED_CREDITS["tiktok"]
    if _host_is(host, "x.com") or _host_is(host, "twitter.com"):
        return "X/Twitter post or profile", _FC_ROUTED_CREDITS["x"]
    return None


def firecrawl_routed_note(url: str, routed) -> str:
    label, upper = routed
    total = upper + FC_JSON_SURCHARGE_CREDITS
    return (f"Firecrawl provider-routed URL {url}: {label} bills up to {upper} credits (upper bound) "
            f"+ {FC_JSON_SURCHARGE_CREDITS} for the json format = {total} credits, not the 1-credit scrape base")


def _extract_format(a):
    fmt = {"type": "json"}
    schema = getattr(a, "schema", None)
    prompt = getattr(a, "prompt", None)
    if schema:
        fmt["schema"] = schema
    if prompt:
        fmt["prompt"] = prompt
    if len(fmt) == 1:
        raise ProviderError("unsupported", "extract needs a JSON schema (--schema) and/or a prompt (--prompt)")
    return fmt


def firecrawl_extract(url, a):
    routed = firecrawl_routed_url(url)
    zdr = bool(getattr(a, "zdr", False))
    redact = getattr(a, "redact_pii", None)
    if routed and (zdr or redact):
        flags = []
        if zdr:
            flags.append("zeroDataRetention (--zdr)")
        if redact:
            flags.append("redactPII (--redact-pii)")
        raise ProviderError("unsupported",
                            f"Firecrawl rejects {' and '.join(flags)} on provider-routed URL {url} ({routed[0]}); "
                            "provider-routed URLs cannot use zeroDataRetention or redactPII")
    if routed:
        NOTES.append(firecrawl_routed_note(url, routed))
    body = {"url": url, "formats": [_extract_format(a)], "onlyMainContent": False}
    if zdr:
        body["zeroDataRetention"] = True
        NOTES.append("Firecrawl zeroDataRetention adds 1 credit/page")
    if redact:
        body["redactPII"] = redact if isinstance(redact, dict) else True
        NOTES.append("Firecrawl redactPII adds 4 credits/page (4 more per extra PDF page)")
    if getattr(a, "timeout", None):
        body["timeout"] = _num(min(max(a.timeout * 1000, 1000), 300000), 120000)
    r = api("firecrawl", "POST", f"{FC}/scrape", body=body, timeout=getattr(a, "timeout", None) or 150)
    data = r.get("data") or {}
    j = data.get("json")
    if j in (None, {}, []):
        warn = r.get("warning") or data.get("warning") or ""
        raise ProviderError("empty", f"nothing extracted{': ' + str(warn)[:150] if warn else ''}")
    return j


def firecrawl_brand(a):
    domain = getattr(a, "domain", None)
    if not domain:
        raise ProviderError("unsupported", "brand needs --domain (the site whose brand should be read)")
    r = api("firecrawl", "POST", f"{FC}/scrape",
            body={"url": "https://" + _domain(domain), "formats": ["branding"]}, timeout=120)
    b = (r.get("data") or {}).get("branding")
    if not b:
        raise ProviderError("empty", "no branding data")
    return b


# ---------------------------------------------------------------- parse

def _multipart(fields: dict, filename: str, filedata: bytes, boundary: str,
               content_type: str = "application/octet-stream") -> bytes:
    """Encode a multipart/form-data body (the only request Firecrawl's /parse accepts)."""
    safe_name = re.sub(r'["\r\n]', "_", filename)
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
                 f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
    parts.append(filedata)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts)


def _send_multipart(url: str, body: bytes, content_type: str, headers: dict, timeout: float):
    """POST a raw body. Separate from http_json because that helper JSON-encodes every body."""
    h = {"User-Agent": USER_AGENT, "Accept": "application/json", "Content-Type": content_type}
    h.update(headers or {})
    if dry_run():
        _dry_run_exit("POST", url, h, {"multipart_bytes": len(body)})
    req = urllib.request.Request(url, data=body, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            raw = e.read()
        except Exception:
            raw = b""
    except (socket.timeout, TimeoutError):
        raise ProviderError("timeout", f"no response within {timeout:.0f}s")
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise ProviderError("timeout", f"no response within {timeout:.0f}s")
        raise ProviderError("network", str(e.reason))
    except OSError as e:
        raise ProviderError("network", str(e))
    text = raw.decode("utf-8", errors="replace")
    if 200 <= status < 300:
        if not text.strip():
            return {}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"_text": text}
    raise _status_error(status, _err_text(text) or f"HTTP {status}")


def _credit_rate() -> float:
    try:
        rate = float(cfg("WS_FIRECRAWL_USD_PER_CREDIT", "0.005"))
    except (TypeError, ValueError):
        return 0.005
    return rate if math.isfinite(rate) and rate > 0 else 0.005


def _pdf_page_budget(a, requested):
    """maxPages for /parse: the explicit value, else what --max-cost affords, else a small default."""
    per_page = _credit_rate() * (5 if getattr(a, "redact_pii", None) else 1)
    cap = getattr(a, "max_cost", None)
    if cap not in (None, ""):
        try:
            cap_usd = float(cap)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"--max-cost must be a number of USD, got {cap!r}")
        allowed = int(cap_usd / per_page + 1e-9)
        if allowed < 1:
            raise ProviderError("unsupported",
                                f"--max-cost ${cap_usd:g} cannot cover one PDF page at ${per_page:g}/page")
        if requested is not None:
            req = _num(requested)
            if not req or req < 1:
                raise ProviderError("unsupported", f"--max-pages must be at least 1, got {requested!r}")
            if req > allowed:
                raise ProviderError("unsupported",
                                    f"--max-pages {req} would cost about ${req * per_page:.2f} at "
                                    f"${per_page:g}/page, over --max-cost ${cap_usd:g}; "
                                    "lower --max-pages or raise --max-cost")
            return req
        NOTES.append(f"--max-cost ${cap_usd:g} caps /parse at {allowed} PDF pages (${per_page:g}/page)")
        return allowed
    if requested is not None:
        req = _num(requested)
        if not req or req < 1:
            raise ProviderError("unsupported", f"--max-pages must be at least 1, got {requested!r}")
        return req
    NOTES.append("Firecrawl /parse bills 1 credit per PDF page; defaulting to 10 pages "
                 "(pass --max-pages to parse more or --max-cost to cap the spend)")
    return 10


def _parse_options(a, filename: str = ""):
    fmts = getattr(a, "formats", None) or getattr(a, "fmt", None) or ["markdown"]
    fmts = _as_list(fmts) or ["markdown"]
    schema, prompt = getattr(a, "schema", None), getattr(a, "prompt", None)
    if schema or prompt:
        jf = {"type": "json"}
        if schema:
            jf["schema"] = schema
        if prompt:
            jf["prompt"] = prompt
        fmts = [x for x in fmts if x.lower() != "json"] + [jf]
    opts = {"formats": fmts}
    pdf = {"type": "pdf"}
    mode = getattr(a, "pdf_mode", None) or ("ocr" if getattr(a, "ocr", False) else None)
    if mode:
        pdf["mode"] = mode
    for key, opt in (("max_pages", "maxPages"), ("pages", "pages"), ("blocks", "blocks"),
                     ("page_markers", "pageMarkers")):
        v = getattr(a, key, None)
        if v not in (None, "", []):
            pdf[opt] = v
    if str(filename).lower().endswith(".pdf"):
        # Always cap PDFs: --pages (per-page markdown) must not bypass --max-cost / the default page budget.
        pdf["maxPages"] = _pdf_page_budget(a, pdf.get("maxPages"))
    if len(pdf) > 1:
        opts["parsers"] = [pdf]
    if getattr(a, "redact_pii", None):
        opts["redactPII"] = True
        NOTES.append("Firecrawl /parse redactPII adds 4 credits/page")
    if getattr(a, "only_main_content", None) is not None:
        opts["onlyMainContent"] = bool(a.only_main_content)
    inc, exc = _as_list(getattr(a, "include_tags", None)), _as_list(getattr(a, "exclude_tags", None))
    if inc:
        opts["includeTags"] = inc
    if exc:
        opts["excludeTags"] = exc
    secs = getattr(a, "timeout", None) or 120
    opts["timeout"] = _num(min(max(secs * 1000, 1000), 300000), 120000)
    return opts


def firecrawl_parse(path, a):
    p = pathlib.Path(str(path))
    if not p.is_file():
        raise ProviderError("unsupported", f"not a readable file: {path}")
    raw = p.read_bytes()
    if len(raw) > 50 * 1024 * 1024:
        raise ProviderError("unsupported", f"Firecrawl /parse accepts at most 50 MB per request ({p.name} is larger)")
    options = _parse_options(a, p.name)
    boundary = "----firecrawl" + uuid.uuid4().hex
    body = _multipart({"options": json.dumps(options, ensure_ascii=False)}, p.name, raw, boundary,
                      mimetypes.guess_type(p.name)[0] or "application/octet-stream")
    timeout = (getattr(a, "timeout", None) or 120) + 30
    r = _send_multipart(f"{FC}/parse", body, f"multipart/form-data; boundary={boundary}", _fc_auth(), timeout)
    if not r.get("success", True):
        raise ProviderError("http", _err_text(json.dumps(r)))
    doc = r.get("data") or {}
    content = doc.get("markdown")
    if not content:
        for k in ("html", "rawHtml", "summary"):
            if doc.get(k):
                content = doc[k]
                break
    extracted = doc.get("json")
    links, images = doc.get("links"), doc.get("images")
    if not content and extracted in (None, {}, []) and not links and not images:
        raise ProviderError("empty", f"/parse returned no content for {p.name}")
    meta = doc.get("metadata") or {}
    out = {"content": content or "", "title": meta.get("title") or ""}
    if extracted not in (None, {}, []):
        out["json"] = extracted
    if links:
        out["links"] = links
    if images:
        out["images"] = images
    num, total = _num(meta.get("numPages")), _num(meta.get("totalPages"))
    if num is not None:
        out["num_pages"] = num
    if total is not None:
        out["total_pages"] = total
        if num is not None and total > num:
            out["truncated"] = True
            NOTES.append(f"parsed only {num} of {total} pages (maxPages); raise --max-pages for the rest")
    if doc.get("pages"):
        out["pages"] = doc["pages"]
    if p.suffix.lower() == ".pdf":
        NOTES.append(f"Firecrawl /parse bills 1 credit per PDF page ({num or '?'} pages); the 1-credit whole-file mode is MCP-only")
    return out


# ---------------------------------------------------------------- monitor

def _mon_schedule(a):
    s = getattr(a, "schedule", None)
    if not s:
        raise ProviderError("unsupported", "monitor create needs --schedule: a 5-field cron like '0 * * * *' "
                                          "or words like 'hourly' (minimum interval 5 minutes)")
    s = str(s).strip()
    fields = s.split()
    is_cron = (len(fields) == 5
               and all(re.match(r"^[\d*/,\-A-Za-z?LW#]+$", f) for f in fields)
               and sum(1 for f in fields if re.search(r"[\d*]", f)) >= 4)
    return {"cron" if is_cron else "text": s, "timezone": getattr(a, "timezone", None) or "UTC"}


def _mon_kind(a) -> str:
    kind = (getattr(a, "target_kind", None) or getattr(a, "monitor_type", None) or "").strip().lower()
    if kind in ("scrape", "page", "url"):
        return "scrape"
    if kind in ("crawl", "site", "website"):
        return "crawl"
    if kind in ("search", "web", "web-scale"):
        return "search"
    if getattr(a, "queries", None):
        return "search"
    t = str(getattr(a, "target", None) or "")
    return "scrape" if "://" in t else "search"


def _target_values(a, *names) -> list:
    """A single --target stays one value (commas and '#'/'?' in URLs are not separators);
    only an explicit list argument such as --queries is comma-split."""
    for n in names:
        v = getattr(a, n, None)
        if isinstance(v, (list, tuple)):
            vals = [str(x).strip() for x in v if str(x).strip()]
        elif v not in (None, ""):
            vals = [str(v).strip()]
        else:
            continue
        if vals:
            return vals
    return []


def _mon_targets(a) -> list:
    kind = _mon_kind(a)
    if kind == "search":
        qs = _as_list(a.queries) if getattr(a, "queries", None) else _target_values(a, "target")
        if not qs:
            raise ProviderError("unsupported", "a web-scale monitor needs --queries (1-12 queries)")
        t = {"type": "search", "queries": qs[:12]}
        if getattr(a, "search_window", None):
            t["searchWindow"] = a.search_window
        if _num(getattr(a, "max_results", None)):
            t["maxResults"] = _num(a.max_results)
        inc = _as_list(getattr(a, "include_domains", None) or getattr(a, "include", None))
        exc = _as_list(getattr(a, "exclude_domains", None) or getattr(a, "exclude", None))
        if inc:
            t["includeDomains"] = inc
        if exc:
            t["excludeDomains"] = exc
        return [t]
    urls = _target_values(a, "target", "targets")
    if not urls:
        raise ProviderError("unsupported", "a page/crawl monitor needs --target URL(s)")
    if kind == "crawl":
        t = {"type": "crawl", "url": urls[0]}
        if _num(getattr(a, "crawl_limit", None) or getattr(a, "limit", None)):
            t["crawlOptions"] = {"limit": _num(getattr(a, "crawl_limit", None) or getattr(a, "limit", None))}
        return [t]
    return [{"type": "scrape", "urls": urls[:50]}]


def _mon_out(m: dict) -> dict:
    targets = m.get("targets") or []
    shown = []
    for t in targets:
        if t.get("url"):
            shown.append(t["url"])
        elif t.get("urls"):
            shown.append(", ".join(t["urls"]))
        elif t.get("queries"):
            shown.append(" | ".join(t["queries"]))
    sched = m.get("schedule") or {}
    out = {"id": m.get("id"), "status": m.get("status"),
           "target": "; ".join(x for x in shown if x),
           "schedule": sched.get("cron") or sched.get("text") or "",
           "events": []}
    if m.get("lastCheckSummary"):
        out["events"].append(m["lastCheckSummary"])
    for k, v in (("goal", m.get("goal")), ("judge", m.get("judgeEnabled")), ("next_run", m.get("nextRunAt")),
                 ("last_run", m.get("lastRunAt")),
                 ("estimated_credits_per_month", m.get("estimatedCreditsPerMonth"))):
        if v is not None:
            out[k] = v
    return out


def _check_out(c: dict) -> dict:
    pages = []
    for p in (c.get("pages") or [])[:50]:
        row = {"url": p.get("url"), "status": p.get("status")}
        j = p.get("judgment") or {}
        if j:
            row["meaningful"] = j.get("meaningful")
            row["reason"] = j.get("reason")
        pages.append(row)
    out = {"id": c.get("id"), "monitor": c.get("monitorId"), "status": c.get("status"),
           "summary": c.get("summary") or {}, "credits": c.get("actualCredits"), "pages": pages}
    for k, v in (("started", c.get("startedAt")), ("finished", c.get("finishedAt")), ("error", c.get("error"))):
        if v:
            out[k] = v
    return out


_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")


def _valid_id(v, what: str) -> str:
    s = str(v or "")
    if not s or not _ID_RE.fullmatch(s):
        raise ProviderError("unsupported", f"invalid {what} {s!r}; use the id returned by the API")
    return urllib.parse.quote(s, safe="")


def _mon_id(a) -> str:
    mid = str(getattr(a, "id", None) or "")
    if not mid:
        raise ProviderError("unsupported", "monitor needs --id (the monitor id)")
    if not _ID_RE.fullmatch(mid):
        raise ProviderError("unsupported", f"monitor: invalid id {mid!r}; use the id returned by the API")
    return mid


def firecrawl_monitor(action, a):
    action = (action or "").lower()
    if action == "create":
        body = {"name": getattr(a, "name", None) or _mon_default_name(a), "schedule": _mon_schedule(a),
                "targets": _mon_targets(a)}
        goal = getattr(a, "goal", None)
        if goal:
            body["goal"] = goal
        if getattr(a, "judge", None) is not None:
            body["judgeEnabled"] = bool(a.judge)
        if getattr(a, "webhook", None):
            body["webhook"] = {"url": a.webhook}
        recipients = _as_list(getattr(a, "email", None) or getattr(a, "email_recipients", None))
        if recipients:
            body["notification"] = {"email": {"enabled": True, "recipients": recipients,
                                             "includeDiffs": bool(getattr(a, "email_diffs", False))}}
        if _num(getattr(a, "retention_days", None)):
            body["retentionDays"] = _num(a.retention_days)
        r = api("firecrawl", "POST", f"{FC}/monitor", body=body, timeout=getattr(a, "timeout", None) or 60)
        m = r.get("data") or r
        if not m.get("id"):
            raise ProviderError("http", f"no monitor id returned: {str(r)[:150]}")
        NOTES.append("monitor checks bill 1 credit/URL (scrape), 1/discovered page (crawl), "
                     "2/10 search results (web) + 1 per judged result; estimates are upper bounds")
        if body.get("goal") and getattr(a, "judge", None) is None:
            NOTES.append("judging is on automatically because a goal was given")
        return _mon_out(m)

    if action == "list":
        params = {"limit": _num(getattr(a, "limit", None), 25), "offset": _num(getattr(a, "offset", None))}
        r = api("firecrawl", "GET", f"{FC}/monitor", params=params, timeout=getattr(a, "timeout", None) or 60)
        rows = [_mon_out(m) for m in r.get("data") or []]
        status = (getattr(a, "status", None) or "").lower()
        if status:
            rows = [x for x in rows if (x.get("status") or "").lower() == status]
        return rows

    if action in ("get", "show"):
        mid = _mon_id(a)
        r = api("firecrawl", "GET", f"{FC}/monitor/{_valid_id(mid, 'monitor id')}",
                timeout=getattr(a, "timeout", None) or 60)
        return _mon_out(r.get("data") or r)

    if action == "delete":
        mid = _mon_id(a)
        api("firecrawl", "DELETE", f"{FC}/monitor/{_valid_id(mid, 'monitor id')}",
            timeout=getattr(a, "timeout", None) or 60)
        return {"id": mid, "status": "deleted", "target": "", "schedule": "", "events": []}

    if action in ("events", "checks"):
        mid = _mon_id(a)
        since = None
        if getattr(a, "since", None):
            try:
                since = parse_when(a.since)
            except SystemExit:
                raise ProviderError("unsupported", f"monitor: can't parse --since {a.since!r}")
        cid = getattr(a, "check_id", None)
        if cid:
            r = api("firecrawl", "GET",
                    f"{FC}/monitor/{_valid_id(mid, 'monitor id')}/checks/{_valid_id(cid, 'check id')}",
                    timeout=getattr(a, "timeout", None) or 60)
            data = r.get("data") or r
            return [_check_out(data)] if isinstance(data, dict) else []
        params = {"limit": _num(getattr(a, "limit", None), 20)}
        if getattr(a, "event_status", None):
            params["status"] = a.event_status
        r = api("firecrawl", "GET", f"{FC}/monitor/{_valid_id(mid, 'monitor id')}/checks", params=params,
                timeout=getattr(a, "timeout", None) or 60)
        checks = r.get("data") or []
        if isinstance(checks, dict):
            checks = checks.get("checks") or checks.get("pages") or [checks]
        rows = [_check_out(c) for c in checks if isinstance(c, dict)]
        if since:
            keep = []
            for row in rows:
                stamp = row.get("finished") or row.get("started")
                try:
                    if stamp and dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")) >= since:
                        keep.append(row)
                except ValueError:
                    keep.append(row)
            rows = keep
        return rows

    if action == "run":
        mid = _mon_id(a)
        r = api("firecrawl", "POST", f"{FC}/monitor/{_valid_id(mid, 'monitor id')}/run",
                timeout=getattr(a, "timeout", None) or 60)
        check = r.get("data") or {}
        return {"id": mid, "status": r.get("status") or check.get("status") or "queued",
                "target": "", "schedule": "", "events": [_check_out(check)] if check else []}

    raise ProviderError("unsupported", f"monitor action {action!r} (use create, list, get, delete, events or run)")


def _mon_default_name(a) -> str:
    t = str(getattr(a, "target", None) or "")
    qs = _as_list(getattr(a, "queries", None))
    if qs:
        t = qs[0]
    t = t.split("://")[-1].split("/")[0] or "monitor"
    return f"{t[:200]} monitor"


# ---------------------------------------------------------------- Alexandria

_ALEX_PROVIDER_RANK = {"apollo": 6, "fullenrich": 5, "data-legion": 4, "data_legion": 4,
                       "people-data-labs": 3, "people_data_labs": 3, "pdl": 3}


def _alex_on(a) -> bool:
    if getattr(a, "alexandria", False):
        return True
    return cfg("WS_FIRECRAWL_ALEXANDRIA", "0").strip().lower() in ("1", "true", "yes", "on")


def _alex_gate(a) -> None:
    if not _alex_on(a):
        raise ProviderError("unsupported",
                            "Alexandria is opt-in: pass --alexandria or set WS_FIRECRAWL_ALEXANDRIA=1. "
                            "It needs a team with Alexandria enabled and each execution is billed at the tool's price.")


def _alex_pin(a):
    params = dict(getattr(a, "params", None) or {})
    prov = getattr(a, "alex_provider", None) or params.pop("provider", None)
    cap = getattr(a, "alex_capability", None) or params.pop("capability", None)
    return prov, cap, params


_ALEX_DISCOVERY_LIMIT = 10  # tools to inspect, independent of how many records the caller wants


def _alex_discover(query: str, a, limit: int = _ALEX_DISCOVERY_LIMIT) -> list:
    body = {"query": query[:500], "sources": ["alexandria"], "limit": max(1, min(limit, 50)),
            "toolDetail": "full", "domainTools": False}
    r = api("firecrawl", "POST", f"{FC}/search", body=body, timeout=getattr(a, "timeout", None) or 60)
    tools = (r.get("data") or {}).get("tools") or []
    if not tools:
        warn = r.get("warning") or ""
        raise ProviderError("empty", f"Alexandria returned no tools for {query[:80]!r}"
                                     f"{' (' + str(warn)[:100] + ')' if warn else ''}")
    return [t for t in tools if isinstance(t, dict)]


_ALEX_KINDS = {
    "people": ("people", "person", "contact", "profile", "candidate", "professional"),
    "company": ("compan", "organization", "organis", "business", "firm"),
}


def _alex_pick(tools: list, kind: str, action: str):
    keys = _ALEX_KINDS.get(kind, (kind,))
    best, best_score = None, -1.0
    for t in tools:
        cap = (t.get("capability") or "").lower()
        text = " ".join((cap, str(t.get("name") or "").lower(), str(t.get("description") or "").lower()))
        if not any(k in text for k in keys):
            continue
        score = 0.0
        if any(k in cap for k in keys):
            score += 6
        if action in cap:
            score += 4
        elif action == "search" and "search" in cap:
            score += 2
        elif action == "enrich" and ("enrich" in cap or "lookup" in cap):
            score += 2
        score += _ALEX_PROVIDER_RANK.get(str(t.get("provider") or "").lower().replace(" ", "-"), 0)
        score -= len(cap) / 1000
        if score > best_score:
            best, best_score = t, score
    return best


def _alex_match_source(tools: list, source: str):
    tokens = [x for x in re.split(r"[^a-z0-9]+", source.lower()) if x]
    hits = []
    for t in tools:
        text = re.split(r"[^a-z0-9]+", f"{t.get('provider') or ''} {t.get('capability') or ''}".lower())
        if all(any(tok in part for part in text) for tok in tokens):
            hits.append(t)
    hits.sort(key=lambda t: (len(str(t.get("capability") or "")), str(t.get("provider") or "")))
    return hits[0] if hits else None


def _alex_opt_map(tool) -> dict:
    out = {}
    for o in (tool or {}).get("options") or []:
        if isinstance(o, dict) and o.get("name"):
            out[str(o["name"])] = o.get("type")
        elif isinstance(o, str):
            out[o] = None
    return out


_OPT_HINTS = {
    "query": ("query", "q", "keyword", "keywords", "search", "semantic_search", "prompt", "text"),
    "title": ("person_titles", "job_titles", "titles", "title", "job_title", "role"),
    "company": ("organization_domains", "company_domains", "company", "companies", "organization",
                "employer", "company_name"),
    "location": ("person_locations", "locations", "location", "city", "country", "geography"),
    "seniority": ("person_seniorities", "seniority", "seniority_level", "level"),
    "name": ("name", "full_name", "person_name"),
    "email": ("email", "emails", "work_email"),
    "linkedin": ("linkedin_url", "linkedin", "profile_url", "url"),
    "domain": ("domain", "company_domain", "website", "organization_domain"),
    "limit": ("limit", "per_page", "page_size", "max_results", "num", "k"),
    "industry": ("industries", "industry", "sector"),
    "employees": ("employee_count", "headcount", "employees", "company_size"),
    "revenue": ("revenue", "annual_revenue", "revenue_range"),
}


def _opt_for(opts: dict, hint: str):
    for h in _OPT_HINTS[hint]:
        for name in opts:
            if name.lower() == h:
                return name, opts[name]

    def tokens(s: str) -> set:
        return {x for x in re.split(r"[^a-z0-9]+", s.lower()) if x}

    for h in _OPT_HINTS[hint]:
        ht = tokens(h)
        for name in opts:
            # Whole-token match only: a hint like 'k' must not capture 'keywords'.
            if ht and ht <= tokens(name):
                return name, opts[name]
    return None, None


def _alex_options(a, fields: dict, extra: dict, tool) -> dict:
    opts = _alex_opt_map(tool)
    out = {}
    for label, value in fields.items():
        if value in (None, "", [], {}):
            continue
        hints = _OPT_HINTS.get(label)
        if not hints:
            NOTES.append(f"no mapping for '{label}'; pass --params JSON to set it")
            continue
        name, typ = (_opt_for(opts, label) if opts else (hints[0], None))
        if not name:
            NOTES.append(f"Alexandria tool publishes no '{label}' option; skipped (pass --params JSON to set it)")
            continue
        if isinstance(value, str) and typ and "array" in str(typ).lower():
            value = _as_list(value)
        out[name] = value
    out.update(extra or {})
    return out


def _alex_cost_note(tool, provider: str, capability: str) -> None:
    if not tool:
        NOTES.append(f"Alexandria {provider}/{capability}: billed at the tool's listed price (pinned, discovery skipped)")
        return
    cost = tool.get("creditsCost")
    if cost is None:
        NOTES.append(f"Alexandria {provider}/{capability}: per-call price not published by discovery")
    else:
        NOTES.append(f"Alexandria {provider}/{capability}: {cost} credits per "
                     f"{'record' if tool.get('perRecord') else 'call'}")


def _alex_run(a, provider: str, capability: str, options: dict):
    body = {"alexandria": {"provider": provider, "capability": capability, "options": options}}
    try:
        r = api("firecrawl", "POST", f"{FC}/scrape", body=body, timeout=getattr(a, "timeout", None) or 120,
                headers={"x-request-id": uuid.uuid4().hex})
    except ProviderError as e:
        msg = e.msg or ""
        if "THIRD_PARTY_DATA_TERMS_REQUIRED" in msg or "requiresAction" in msg:
            raise ProviderError("forbidden", "a provider needs its data terms accepted by an org admin "
                                             f"(THIRD_PARTY_DATA_TERMS_REQUIRED): {msg[:200]}")
        raise
    items = (r.get("data") or {}).get("alexandria") or []
    if not items:
        raise ProviderError("empty", "Alexandria returned no result item")
    item = items[0]
    if item.get("error"):
        raise ProviderError("http", f"{provider}/{capability}: {_err_text(json.dumps(item))}")
    return item.get("data"), (r.get("data") or {})


def _norm_person(d: dict) -> dict:
    comp = _first(d, "company", "organization", "employer", "current_company")
    if isinstance(comp, dict):
        comp_name = comp.get("name")
        dom = comp.get("domain") or comp.get("website")
    else:
        comp_name, dom = comp, _first(d, "company_domain", "organization_domain")
    loc = _first(d, "location", "city")
    if isinstance(loc, dict):
        loc = ", ".join(str(x) for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
    emails = _as_list(_first(d, "emails", "email"))
    phones = _as_list(_first(d, "phones", "phone_numbers", "phone"))
    name = _first(d, "name", "full_name")
    if not name:
        name = " ".join(str(x) for x in (d.get("first_name"), d.get("last_name")) if x)
    return {"name": name or "", "title": _first(d, "title", "job_title", "headline", "position"),
            "company": comp_name, "domain": dom, "location": loc,
            "linkedin": _first(d, "linkedin_url", "linkedin", "linkedinUrl", "profile_url"),
            "email": emails[0] if emails else None, "emails": emails or None, "phones": phones or None,
            "sources": _urls(d.get("sources"), d.get("url"), d.get("linkedin_url"), d.get("profile_url")) or None}


def _norm_company(d: dict) -> dict:
    hq = _first(d, "headquarters", "hq", "location", "address")
    if isinstance(hq, dict):
        hq = {k: v for k, v in (("country", hq.get("country")), ("city", hq.get("city") or hq.get("locality")))
              if v}
    elif hq:
        hq = {"city": str(hq)}
    else:
        hq = {}
    domain = _first(d, "domain", "primary_domain", "website")
    if isinstance(domain, str):
        domain = _domain(domain)
    socials = _first(d, "socials", "social_links")
    if not isinstance(socials, dict):
        socials = {}
        for k in ("linkedin_url", "twitter_url", "x_url", "facebook_url", "github_url"):
            if d.get(k):
                socials[k.replace("_url", "")] = d[k]
    return {"name": _first(d, "name", "company_name", "legal_name"), "domain": domain,
            "description": _first(d, "description", "summary", "about", "tagline"),
            "industry": _first(d, "industry", "industries", "sector"), "hq": hq or None,
            "employees": _num(_first(d, "employee_count", "employees", "headcount", "num_employees")),
            "founded": _num(_first(d, "founded", "founded_year", "year_founded")),
            "revenue": _first(d, "revenue", "annual_revenue", "revenue_range"),
            "funding": _first(d, "funding", "total_funding", "funding_total"),
            "socials": socials or None,
            "emails": _as_list(_first(d, "emails", "email")) or None,
            "phones": _as_list(_first(d, "phones", "phone_numbers", "phone")) or None,
            "tech": _as_list(_first(d, "tech", "tech_stack", "technologies")) or None,
            "sources": _urls(d.get("sources"), d.get("url"), d.get("website"), d.get("linkedin_url")) or None}


def _people_query(a, action: str) -> str:
    if action == "enrich":
        q = " ".join(str(x) for x in (getattr(a, "name", None), getattr(a, "company", None),
                                      getattr(a, "linkedin_url", None), getattr(a, "email", None),
                                      getattr(a, "domain", None)) if x)
    else:
        q = getattr(a, "query", None) or ""
    if not q:
        raise ProviderError("unsupported", "people needs --query (search) or --linkedin-url/--email/--name+--company (enrich)")
    return q


def firecrawl_people(a):
    _alex_gate(a)
    action = (getattr(a, "action", None) or
              ("enrich" if any(getattr(a, k, None) for k in ("linkedin_url", "email")) else "search")).lower()
    action = "enrich" if action.startswith("enrich") else "search"
    provider, capability, extra = _alex_pin(a)
    tool = None
    if not (provider and capability):
        query = _people_query(a, action)
        tools = _alex_discover(query, a)
        tool = _alex_pick(tools, "people", action)
        if not tool:
            raise ProviderError("unsupported", "Alexandria returned no people tool for this request")
        provider, capability = tool.get("provider"), tool.get("capability")
        _alex_cost_note(tool, provider, capability)
    if action == "search":
        filters = dict(getattr(a, "filters", None) or {})
        fields = {"query": _people_query(a, action)}
        fields.update({k: filters.get(k) for k in ("title", "company", "location", "seniority")})
        fields["limit"] = _num(getattr(a, "num", None))
    else:
        fields = {"name": getattr(a, "name", None), "company": getattr(a, "company", None),
                  "email": getattr(a, "email", None), "linkedin": getattr(a, "linkedin_url", None),
                  "domain": getattr(a, "domain", None)}
    data, _ = _alex_run(a, provider, capability, _alex_options(a, fields, extra, tool))
    recs = [_norm_person(x) for x in _payload_list(data) if isinstance(x, dict)]
    recs = [r for r in recs if r.get("name") or r.get("linkedin") or r.get("email")]
    if not recs:
        raise ProviderError("empty", f"Alexandria {provider}/{capability} returned no people records")
    n = _num(getattr(a, "num", None))
    return {"records": recs[:n] if n else recs, "mode": f"alexandria:{provider}/{capability}"}


def _company_query(a, action: str) -> str:
    if action == "enrich":
        q = " ".join(str(x) for x in (getattr(a, "domain", None), getattr(a, "name", None),
                                      getattr(a, "query", None)) if x)
    else:
        q = getattr(a, "query", None) or ""
    if not q:
        raise ProviderError("unsupported", "company needs --query (search) or --domain/--name (enrich)")
    return q


def firecrawl_company(a):
    _alex_gate(a)
    action = (getattr(a, "action", None) or
              ("enrich" if any(getattr(a, k, None) for k in ("domain", "name")) else "search")).lower()
    action = "enrich" if action.startswith("enrich") else "search"
    provider, capability, extra = _alex_pin(a)
    tool = None
    if not (provider and capability):
        query = _company_query(a, action)
        tools = _alex_discover(query, a)
        tool = _alex_pick(tools, "company", action)
        if not tool:
            raise ProviderError("unsupported", "Alexandria returned no company tool for this request")
        provider, capability = tool.get("provider"), tool.get("capability")
        _alex_cost_note(tool, provider, capability)
    if action == "search":
        filters = dict(getattr(a, "filters", None) or {})
        fields = {"query": _company_query(a, action)}
        fields.update({k: filters.get(k) for k in ("industry", "location", "employees", "revenue")})
        fields["limit"] = _num(getattr(a, "num", None))
    else:
        fields = {"domain": getattr(a, "domain", None), "name": getattr(a, "name", None)}
    data, _ = _alex_run(a, provider, capability, _alex_options(a, fields, extra, tool))
    recs = [_norm_company(x) for x in _payload_list(data) if isinstance(x, dict)]
    recs = [r for r in recs if r.get("name") or r.get("domain")]
    if not recs:
        raise ProviderError("empty", f"Alexandria {provider}/{capability} returned no company records")
    n = _num(getattr(a, "num", None))
    return {"records": recs[:n] if n else recs, "mode": f"alexandria:{provider}/{capability}"}


def firecrawl_connector(a):
    _alex_gate(a)
    source = str(getattr(a, "source", None) or "").strip()
    if not source:
        raise ProviderError("unsupported", "connector needs --source (e.g. pubmed, clinicaltrials, sec-gov, "
                                          "or a provider/capability like apollo/people/search)")
    query = str(getattr(a, "query", None) or source)
    provider, capability, extra = _alex_pin(a)
    tool = None
    if not (provider and capability):
        if "/" in source:
            provider, capability = source.split("/", 1)
        else:
            tools = _alex_discover(source, a)
            tool = _alex_match_source(tools, source)
            if not tool:
                raise ProviderError("unsupported", f"Alexandria has no tool matching {source!r} "
                                                   "(discovered: " +
                                                   ", ".join(f"{t.get('provider')}/{t.get('capability')}" for t in tools[:6]) + ")")
            provider, capability = tool.get("provider"), tool.get("capability")
            _alex_cost_note(tool, provider, capability)
    fields = {"query": query, "limit": _num(getattr(a, "num", None))}
    data, _ = _alex_run(a, provider, capability, _alex_options(a, fields, extra, tool))
    results = [x for x in _payload_list(data)]
    if not results:
        raise ProviderError("empty", f"Alexandria {provider}/{capability} returned no results")
    n = _num(getattr(a, "num", None))
    return {"results": results[:n] if n else results, "mode": f"alexandria:{provider}/{capability}"}


# ---------------------------------------------------------------- research index

def _paper_ids(p: dict) -> dict:
    ids = p.get("ids") if isinstance(p.get("ids"), dict) else {}
    return {str(k): (v if isinstance(v, list) else [v]) for k, v in ids.items()}


def _paper_links(p: dict):
    ids = _paper_ids(p)
    pid = str(p.get("primaryId") or "")

    def one(ns):
        return (ids.get(ns) or [None])[0]

    if pid.startswith("arxiv:") or one("arxiv"):
        aid = pid.split(":", 1)[1] if pid.startswith("arxiv:") else one("arxiv")
        return f"https://arxiv.org/abs/{aid}", f"https://arxiv.org/pdf/{aid}", None
    if pid.startswith("doi:") or one("doi"):
        doi = pid.split(":", 1)[1] if pid.startswith("doi:") else one("doi")
        return f"https://doi.org/{doi}", None, doi
    if pid.startswith("pmid:") or one("pmid"):
        pmid = pid.split(":", 1)[1] if pid.startswith("pmid:") else one("pmid")
        return f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/", None, None
    if pid.startswith("pmcid:") or one("pmcid"):
        pmcid = pid.split(":", 1)[1] if pid.startswith("pmcid:") else one("pmcid")
        return f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/", None, None
    if pid.startswith("web:"):
        return pid[4:], None, None
    return None, None, None


def _paper_row(p: dict) -> dict:
    authors = p.get("authors") or []
    if isinstance(authors, str):
        authors = [a.strip() for a in authors.split(",") if a.strip()]
    date = str(p.get("createdDate") or "")
    url, pdf, doi = _paper_links(p)
    abstract = p.get("abstract") or ""
    return {"title": p.get("title") or "", "authors": authors,
            "year": _num(date[:4]) if re.match(r"^\d{4}", date) else None,
            "venue": "", "citations": None, "abstract": abstract, "url": url, "pdf_url": pdf,
            "doi": doi, "snippet": collapse(abstract)[:400], "date": date,
            "id": p.get("paperId"), "primary_id": p.get("primaryId"), "score": p.get("score")}


_SORT_ALIASES = {"date": "date_desc", "newest": "date_desc", "latest": "date_desc",
                 "recent": "date_desc", "oldest": "date_asc", "date_asc": "date_asc"}


def firecrawl_scholar(a):
    query = str(getattr(a, "query", None) or "").strip()
    if not query:
        raise ProviderError("unsupported", "scholar needs --query (what to search the research index for)")
    k = _num(getattr(a, "num", None), 20) or 20
    params = {"query": query, "k": k}
    authors, categories = getattr(a, "authors", None), getattr(a, "categories", None)
    if authors:
        params["authors"] = authors
    if categories:
        params["categories"] = categories
    since, until = _day(getattr(a, "since", None)), _day(getattr(a, "until", None))
    if since:
        params["from"] = since
    if until:
        params["to"] = until
    sort = str(getattr(a, "sort", None) or "").strip().lower()
    if sort:
        params["sort"] = _SORT_ALIASES.get(sort, sort)
    r = api("firecrawl", "GET", f"{FC}/search/research/papers", params=params,
            timeout=getattr(a, "timeout", None) or 60)
    rows = [_paper_row(p) for p in r.get("results") or []]
    if not rows:
        raise ProviderError("empty", "no papers matched")
    return {"results": rows[:k], "mode": "firecrawl research index (free)"}


def _paper_id(s) -> str:
    s = str(s or "").strip()
    if re.match(r"^(arxiv|pmid|pmcid|doi):", s, re.I):
        return s
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", s)
    if m:
        return "arxiv:" + m.group(1)
    m = re.search(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)", s)
    if m:
        return "pmid:" + m.group(1)
    m = re.search(r"doi\.org/(10\.[^\s?#]+)", s)
    if m:
        return "doi:" + m.group(1)
    if re.match(r"^10\.\d{4,9}/\S+$", s):
        return "doi:" + s
    if re.match(r"^[0-9]{4}\.[0-9]{4,5}(v\d+)?(\.pdf)?$", s):
        return "arxiv:" + s.removesuffix(".pdf")
    if s.isdigit():
        return "pmid:" + s
    return s


def firecrawl_scholar_read(identifier, a):
    pid = _paper_id(identifier)
    k = _num(getattr(a, "num", None) or getattr(a, "passages", None), 4) or 4
    mode = (getattr(a, "mode", None) or "").strip().lower()
    base = f"{FC}/search/research/papers/{urllib.parse.quote(pid, safe=':')}"
    if mode in ("similar", "citers", "references"):
        intent = getattr(a, "intent", None) or getattr(a, "query", None)
        if not intent:
            raise ProviderError("unsupported", "related-paper modes need --intent (what to rank the candidates for)")
        params = {"intent": intent, "mode": mode, "k": k}
        anchors = _as_list(getattr(a, "anchors", None))
        if anchors:
            params["anchor"] = [_paper_id(x) for x in anchors]
        r = api("firecrawl", "GET", base + "/similar", params=params, timeout=getattr(a, "timeout", None) or 90)
        rows = [_paper_row(p) for p in r.get("results") or []]
        if not rows:
            raise ProviderError("empty", f"no {mode} papers for {identifier}")
        return {"title": f"{mode} papers for {identifier}", "content": "", "results": rows[:k], "mode": mode}
    params = {}
    query = getattr(a, "query", None) or getattr(a, "question", None)
    if query:
        params = {"query": query, "k": k}
    try:
        r = api("firecrawl", "GET", base, params=params, timeout=getattr(a, "timeout", None) or 90)
    except ProviderError as e:
        if e.status == 404:
            raise ProviderError("empty", f"paper not found: {identifier}")
        raise
    paper = r.get("paper") or {}
    if not paper:
        raise ProviderError("empty", f"paper not found: {identifier}")
    passages = [p.get("text") for p in r.get("passages") or [] if isinstance(p, dict) and p.get("text")]
    content = "\n\n".join(passages) if passages else (paper.get("abstract") or "")
    if not content:
        raise ProviderError("empty", f"no text for {identifier}")
    url, pdf, doi = _paper_links({"primaryId": pid, "ids": paper.get("ids") or {}})
    authors = paper.get("authors") or []
    if isinstance(authors, str):
        authors = [x.strip() for x in authors.split(",") if x.strip()]
    date = str(paper.get("createdDate") or "")
    out = {"title": paper.get("title") or "", "content": content, "url": url, "pdf_url": pdf, "doi": doi,
           "authors": authors, "year": _num(date[:4]) if re.match(r"^\d{4}", date) else None,
           "mode": "read" if passages else "inspect"}
    if passages:
        out["passages"] = passages
    return out


# ---------------------------------------------------------------- leads (Agent)

_LEAD_TYPES = {"integer": "integer", "int": "integer", "number": "number", "float": "number",
               "boolean": "boolean", "bool": "boolean", "array": "array", "list": "array"}


def _lead_columns(a) -> list:
    """--columns as dicts, accepting a JSON string, a comma-separated string or bare names."""
    cols = getattr(a, "columns", None)
    if isinstance(cols, str):
        raw = cols.strip()
        if raw.startswith(("[", "{")):
            try:
                cols = json.loads(raw)
            except json.JSONDecodeError:
                raise ProviderError("unsupported", "leads --columns: invalid JSON; pass [{\"name\": ...}] or names")
        else:
            cols = [x.strip() for x in raw.split(",") if x.strip()]
    if isinstance(cols, dict):
        cols = [cols]
    if not isinstance(cols, (list, tuple)):
        raise ProviderError("unsupported", "leads needs --columns: a list of {name, description, type}")
    out = []
    for c in cols:
        if isinstance(c, str):
            if c.strip():
                out.append({"name": c.strip()})
        elif isinstance(c, dict):
            out.append(c)
        else:
            raise ProviderError("unsupported", f"leads --columns: each column must be a name or object, got {c!r}")
    return out


def _leads_schema(columns: list) -> dict:
    props = {}
    for c in columns:
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        spec = {"type": _LEAD_TYPES.get(str(c.get("type") or "string").lower(), "string")}
        if c.get("description"):
            spec["description"] = str(c["description"])
        props[name] = spec
    if not props:
        raise ProviderError("unsupported", "leads needs --columns: a list of {name, description, type}")
    props["_sources"] = {"type": "array", "items": {"type": "string"},
                         "description": "URLs the values in this row came from"}
    # No per-column `required`: the prompt tells the agent to leave unknown values out
    # rather than invent them, so a required field would push it to hallucinate.
    return {"type": "object",
            "properties": {"rows": {"type": "array", "description": "One object per lead",
                                    "items": {"type": "object", "properties": props}}},
            "required": ["rows"]}


def _leads_prompt(a, columns: list) -> str:
    num = _num(getattr(a, "num", None), 10) or 10
    lines = [f"Build a list of up to {num} leads matching this description: {getattr(a, 'query', '')}",
             "Return exactly one JSON object with a `rows` array; one row per lead."]
    for c in columns:
        lines.append(f"- {c.get('name')}: {c.get('description') or c.get('type') or 'string'}")
    lines.append("Put the source URLs for each row in `_sources`. Leave a field out when the value is unknown; "
                 "never invent contact details.")
    excluded = _as_list(getattr(a, "exclude", None))
    if excluded:
        lines.append("Exclude these companies/people: " + ", ".join(excluded))
    return "\n".join(lines)


def _leads_rows(data) -> list:
    if isinstance(data, dict):
        for k in ("rows", "results", "data", "leads", "items"):
            if isinstance(data.get(k), list):
                data = data[k]
                break
    if not isinstance(data, list):
        return []
    rows = []
    for r in data:
        if not isinstance(r, dict):
            continue
        row = dict(r)
        src = row.get("_sources") or row.get("sources") or row.get("source_urls")
        row.pop("sources", None)
        row.pop("source_urls", None)
        if src and "_sources" not in row:
            row["_sources"] = _as_list(src) if not isinstance(src, list) else [str(x) for x in src]
        rows.append(row)
    return rows


def finish_firecrawl_leads(jid, max_wait):
    agent = _valid_id(jid, "firecrawl agent id")
    st = poll(lambda: api("firecrawl", "GET", f"{FC}/agent/{agent}", timeout=60),
              lambda s: s.get("status") in ("completed", "failed"), max_wait, 5, f"firecrawl-leads:{jid}")
    partial = st.get("status") != "completed"
    data = st.get("partial") if partial else st.get("data")
    rows = _leads_rows(data)
    if not rows:
        raise ProviderError("http", f"agent {st.get('status')}: "
                                    f"{st.get('error') or st.get('stopReason') or 'no rows'}")
    if partial:
        NOTES.append(f"agent stopped early ({st.get('stopReason') or st.get('status')}); rows are partial")
    cols = list(dict.fromkeys(k for r in rows for k in r if k != "_sources"))
    return {"rows": rows, "columns": cols, "mode": "firecrawl-agent:spark-2" + (" · partial" if partial else "")}


def firecrawl_leads(a):
    columns = _lead_columns(a)
    if not columns:
        raise ProviderError("unsupported", "leads needs --columns: a list of {name, description, type}")
    if not str(getattr(a, "query", None) or "").strip():
        raise ProviderError("unsupported", "leads needs --query (the ideal-customer description)")
    max_credits = _num(getattr(a, "max_credits", None))
    if max_credits is not None and max_credits < 1:
        max_credits = None
    max_cost = getattr(a, "max_cost", None)
    cap_credits = None
    if max_cost not in (None, ""):
        try:
            cost = float(max_cost)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"--max-cost must be a number of USD, got {max_cost!r}")
        rate = _credit_rate()
        cap_credits = int(cost / rate)
        if cap_credits < 1:
            raise ProviderError("unsupported", f"--max-cost ${max_cost} is below one credit at ${rate}/credit")
    if max_credits is None:
        if cap_credits is None:
            raise ProviderError("unsupported", "leads only runs on the Firecrawl Agent, which bills credits: "
                                               "set --max-cost (USD) or --max-credits to authorise the spend")
        max_credits = cap_credits
        NOTES.append(f"--max-cost ${max_cost} capped at {max_credits} agent credits (${rate}/credit, "
                     "override with WS_FIRECRAWL_USD_PER_CREDIT); the agent stops at that cap")
    elif cap_credits is not None and cap_credits < max_credits:
        NOTES.append(f"--max-credits {max_credits} capped to {cap_credits} by --max-cost ${max_cost} "
                     f"(${rate}/credit)")
        max_credits = cap_credits
    body = {"prompt": _leads_prompt(a, columns), "schema": _leads_schema(columns), "maxCredits": max_credits}
    effort = {"minimal": "low", "low": "low", "medium": "medium", "high": "high"}.get(
        str(getattr(a, "effort", "") or "").lower())
    if effort:
        body["effort"] = effort
    if getattr(a, "zdr", False):
        body["zeroDataRetention"] = True
    r = api("firecrawl", "POST", f"{FC}/agent", body=body, timeout=getattr(a, "timeout", None) or 60)
    jid = r.get("id")
    if not jid:
        raise ProviderError("http", f"could not start the agent: {str(r)[:150]}")
    res = finish_firecrawl_leads(jid, _max_wait(a, 600))
    res["columns"] = [str(c.get("name")) for c in columns if c.get("name")]
    return res


CAPS = {
    "extract": firecrawl_extract,
    "parse": firecrawl_parse,
    "brand": firecrawl_brand,
    "company": firecrawl_company,
    "people": firecrawl_people,
    "leads": firecrawl_leads,
    "monitor": firecrawl_monitor,
    "scholar": firecrawl_scholar,
    "scholar_read": firecrawl_scholar_read,
    "connector": firecrawl_connector,
}

# job-handle prefix -> (op, finisher(id, max_wait))
JOBS = {
    "firecrawl-leads": ("leads", finish_firecrawl_leads),
}
