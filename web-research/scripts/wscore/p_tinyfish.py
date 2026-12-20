"""wscore.p_tinyfish: TinyFish adapters for the everyday `ws` commands.

Products: TinySearch (api.search.tinyfish.ai), TinyFetch (api.fetch.tinyfish.ai), TinyAgent and TinyResearch
(agent.tinyfish.ai). CAPS maps an op name to its adapter; registry.py builds the per-op tables from it.
See reference/ARCHITECTURE.md.

Billing (docs.tinyfish.ai/account-billing/limits.md and wallet.md):
- Hobby (free; every account starts here): TinyFetch is free up to 1,000 URLs/day (150/min). For TinySearch
  (30/min) the pricing page says 500 requests/hour while limits.md and the error example say a daily allowance
  resetting at 00:00 UTC, so core.py follows the window_seconds in the error. Free searches/fetches never draw
  on the wallet. Once an allowance is used up, Hobby returns 429 even when the wallet has funds
  (details.reason "free_allowance_exhausted"); paid search/fetch needs Builder ($0.005/search, $0.001/URL)
  or a FastPass.
- TinyAgent ($0.016/step), TinyResearch ($2 deep / $3 max per completed run) and the other products are billed
  to the wallet on every plan and are NOT reset at midnight. core.py pauses `tinyfish:search` / `tinyfish:fetch`
  for the reported window (without one: an hour for search, until 00:00 UTC for fetch); wallet products use
  the normal cooldown.
"""


from __future__ import annotations

from .core import *  # noqa: F401,F403

TF_SEARCH_MAX_PAGE = 10          # docs: `page` is 0-indexed, maximum 10 (~10 results per page)
TF_FETCH_MAX_URLS = 10           # docs: at most 10 URLs per request
TF_FETCH_MAX_TIMEOUT_MS = 110000  # docs: per_url_timeout_ms is 1-110000
RESEARCH_PRICES = {"deep": 2.0, "max": 3.0}
AGENT_STEP_PRICE = 0.016         # docs: $0.016 per agent step
AGENT_BETA_KEYS = ("mode", "max_steps")  # 403 FORBIDDEN on accounts that are not in the beta program

FETCH_ERROR_KINDS = {
    "bot_blocked": "blocked",
    "login_required": "blocked",
    "proxy_error": "blocked",
    "timeout": "timeout",
    "target_unreachable": "network",
    "page_not_found": "http",
    "target_http_error": "http",
    "content_too_large": "http",
    "empty_content": "empty",
    "selector_not_matched": "empty",
    "selector_unsupported": "unsupported",
    "conditional_unsupported": "unsupported",
    "invalid_url": "unsupported",
    "invalid_redirect_url": "unsupported",
}


def _as_list(v) -> list:
    """A list arg, or a comma-separated string (the command layer may hand either one)."""
    if not v:
        return []
    if isinstance(v, str):
        return [s.strip() for s in v.split(",") if s.strip()]
    return [str(s).strip() for s in v if str(s).strip()]


def _domain_list(v) -> list:
    return [_domain(s) for s in _as_list(v) if s]


def _fit_domains(include: list, exclude: list, limit: int = 1000):
    """Trim the two comma-joined domain lists so their combined length fits the TinySearch cap."""
    kept, used, dropped = [], 0, 0
    for domains in (include, exclude):
        out = []
        for d in domains:
            extra = len(d) + (1 if out else 0)
            if used + extra > limit:
                dropped += 1
                continue
            out.append(d)
            used += extra
        kept.append(out)
    return kept[0], kept[1], dropped


def _int_arg(v, lo: int, hi: int):
    """Clamp an optional integer arg into [lo, hi]; None when absent or not a number."""
    if v in (None, ""):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return max(lo, min(hi, n))


def _wait(a, default: float = 480) -> float:
    """`a.max_wait` in seconds; None or a bad value falls back to the default (0 is a real value)."""
    v = getattr(a, "max_wait", None)
    if v is None:
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _selector_list(v) -> list:
    out = []
    for s in _as_list(v):
        if len(s) > 1000:
            NOTES.append("tinyfish fetch: selectors longer than 1000 chars were dropped")
            continue
        out.append(s)
    if len(out) > 20:
        NOTES.append("tinyfish fetch: at most 20 selectors are used")
        out = out[:20]
    return out


# ---------------------------------------------------------------- TinyResearch

def _research_mode(a) -> str:
    """`max` ($3) only on an explicit --effort max or WS_TINYFISH_RESEARCH_MODE=max; everything else is deep ($2)."""
    effort = (getattr(a, "effort", None) or "").strip().lower()
    env = cfg("WS_TINYFISH_RESEARCH_MODE").strip().lower()
    return "max" if effort == "max" or env == "max" else "deep"


_CONSENT_EFFORTS = ("high", "xhigh", "ultra", "max", "deep")  # lower efforts never start a $2 run


def _research_consent(a, mode: str) -> None:
    """Refuse (unsupported) unless the user opted into the paid run: an explicit --effort, the
    WS_TINYFISH_RESEARCH_MODE env var, or a --budget that covers the mode price. A cap below the
    price is a hard refusal, never rounded up so the call can start."""
    price = RESEARCH_PRICES[mode]
    budget = getattr(a, "budget_usd", None)
    cap = None
    if budget not in (None, ""):
        try:
            cap = float(budget)
        except (TypeError, ValueError):
            raise ProviderError("unsupported", f"tinyfish research: --budget {budget!r} is not a number")
        if cap < price:
            raise ProviderError("unsupported",
                                f"tinyfish research {mode} costs ${price:g} per completed run; "
                                f"the ${cap:g} budget is below it")
    effort = (getattr(a, "effort", None) or "").strip().lower()
    if effort in _CONSENT_EFFORTS or cfg("WS_TINYFISH_RESEARCH_MODE").strip() or cap is not None:
        if cap is not None:
            NOTES.append(f"tinyfish research: ${cap:g} budget covers the ${price:g} {mode} run")
        return
    raise ProviderError("unsupported",
                        f"tinyfish research {mode} costs ${price:g} per completed run; start it only with "
                        f"an explicit --effort, --budget {price:g} or WS_TINYFISH_RESEARCH_MODE")


def _research_body(a, mode: str) -> dict:
    body = {"query": a.query[:10000], "mode": mode}
    lang = getattr(a, "output_language", None)
    if lang:
        body["output_language"] = str(lang).strip()
    inc, exc = _domain_list(getattr(a, "include", None)), _domain_list(getattr(a, "exclude", None))
    if inc or exc:
        mode_ = (getattr(a, "domain_mode", None) or "include").strip().lower()
        if mode_ not in ("include", "exclusive"):
            NOTES.append(f"tinyfish research: unknown domain mode {mode_!r}; using include")
            mode_ = "include"
        if len(inc) > 150 or len(exc) > 150:
            NOTES.append("tinyfish research: domain_filter accepts at most 150 domains per list")
        body["domain_filter"] = {"mode": mode_, "domains": inc[:150], "block": exc[:150]}
    sess = getattr(a, "session_id", None)
    prior = getattr(a, "prior_run_id", None)
    cont = getattr(a, "continue_id", None)
    if sess:
        body["session_id"] = str(sess)
        if prior:
            NOTES.append("tinyfish research: session_id and prior_run_id are mutually exclusive; used session_id")
    elif prior or cont:
        # continue_id is documented as "follow-up on an earlier run", so it maps to prior_run_id.
        body["prior_run_id"] = str(prior or cont)
    return body


def _research_result(st: dict, rid: str) -> dict:
    dr = st.get("deep_result") if isinstance(st.get("deep_result"), dict) else {}
    rep = dr.get("result")
    status = str(st.get("status") or "").upper()
    text = rep if isinstance(rep, str) else None
    structured = None if isinstance(rep, str) else rep
    partial = False
    if text in (None, "") and structured is None and st.get("quick_result_summary"):
        text = st["quick_result_summary"]  # runs made before standard mode was removed
        partial = True
        NOTES.append("tinyfish research: showing quick_result_summary (interim findings)")
    term = dr.get("termination_reason")
    if term == "synthesis_failed":
        partial = True
        NOTES.append("tinyfish research: termination_reason=synthesis_failed; the report holds interim findings")
    if status and status != "COMPLETED":
        partial = True
        NOTES.append(f"tinyfish research: run ended {status}; returning its partial/interim findings")
    if text in (None, "") and structured is None:
        raise ProviderError("empty", f"research {status or 'done'} returned no report")
    out = {"text": text, "structured": structured, "grounding": dr.get("citations"), "run": rid,
           "run_ids": st.get("run_ids") or []}
    stop = term or status or None
    if stop:
        out["stop"] = stop
    if term:
        out["termination_reason"] = term
    if dr.get("freshness_report"):
        out["freshness_report"] = dr["freshness_report"]
    if partial:
        out["partial"] = True
    return out


def finish_tinyfish_research(rid, max_wait):
    st = poll(lambda: api("tinyfish", "GET", f"{TF_AGENT}/research-run/{rid}", timeout=60),
              lambda s: str(s.get("status", "")).upper() in ("COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"),
              max_wait, 10, f"tinyfish-research:{rid}")
    status = str(st.get("status") or "").upper()
    dr = st.get("deep_result") if isinstance(st.get("deep_result"), dict) else {}
    if status != "COMPLETED" and not dr.get("result") and not st.get("quick_result_summary"):
        raise ProviderError("http", f"research {st.get('status')}: {_err_text(json.dumps(st.get('error') or {}))}")
    return _research_result(st, rid)


def tinyfish_research(a):
    """TinyResearch async: $2 deep / $3 max per completed run (failed, timed-out and cancelled runs are free)."""
    if getattr(a, "schema", None):
        raise ProviderError("unsupported", "tinyfish research has no output schema; use exa or parallel "
                                           "for a structured report")
    mode = _research_mode(a)
    _research_consent(a, mode)
    NOTES.append(f"tinyfish research ({mode}) is billed at ${RESEARCH_PRICES[mode]:.0f} per completed run")
    body = _research_body(a, mode)
    try:
        r = api("tinyfish", "POST", f"{TF_AGENT}/automation/run-research-async", body=body, timeout=60)
    except ProviderError as e:
        if e.status == 429:
            raise ProviderError("rate", "TinyFish allows 5 concurrent research runs and all are in progress; wait for "
                                       "one to finish or cancel it (ws job --cancel / POST /v1/research-run/{id}/cancel). "
                                       + e.msg, 429)
        if e.status == 503:
            raise ProviderError("rate", "TinyFish research is temporarily unavailable (SERVICE_BUSY); retry shortly. "
                                       + e.msg, 503)
        raise
    rid = r.get("research_run_id") or r.get("id")
    if r.get("error") or not rid:
        raise ProviderError("http", f"could not start research: {_err_text(json.dumps(r.get('error') or r))}")
    return finish_tinyfish_research(rid, _wait(a, 480))


def tinyfish_research_runs(a):
    """List saved TinyResearch runs (GET /v1/research-run); newest first. `a: status, query, num, cursor, sort`."""
    params = {"limit": _int_arg(getattr(a, "num", None), 1, 100) or 20,
              "sort_direction": (getattr(a, "sort", None) or "desc").strip().lower()}
    for k in ("status", "query", "created_after", "created_before", "cursor"):
        v = getattr(a, k, None)
        if v:
            params[k] = str(v)
    r = api("tinyfish", "GET", f"{TF_AGENT}/research-run", params=params, timeout=30)
    rows = [{"id": x.get("research_run_id"), "status": x.get("status"), "query": x.get("query") or "",
             "created_at": x.get("created_at"), "completed_at": x.get("completed_at"),
             "run_ids": x.get("run_ids") or []} for x in (r.get("data") or [])]
    nxt = (r.get("pagination") or {}).get("next_cursor")
    if nxt:
        NOTES.append(f"tinyfish research runs: next cursor {nxt}")
    return rows


def cancel_tinyfish_research(rid):
    r = api("tinyfish", "POST", f"{TF_AGENT}/research-run/{rid}/cancel", timeout=30)
    status = r.get("status") or "?"
    return f"tinyfish-research:{rid} -> {status}" + ("" if r.get("cancelled") else " (no change)")


# ------------------------------------------------------------------- TinyAgent

def _agent_body(url, goal, a) -> dict:
    body = {"url": url, "goal": goal}
    schema = getattr(a, "schema", None)
    if schema:
        body["output_schema"] = schema  # native validated schema; a bad one is a 400 before any step is billed
    dur = _int_arg(getattr(a, "max_duration", None), 1, 86400)
    if dur is None:
        dur = 420  # bounds wallet spend; a run the local --max-wait gives up on keeps billing remotely
        NOTES.append("tinyfish agent: wall clock defaults to 420s to bound spend (pass --max-duration to change)")
    ac = {"max_duration_seconds": dur}
    steps = _int_arg(getattr(a, "max_steps", None), 1, 500)
    if steps:
        ac["max_steps"] = steps
    if getattr(a, "strict", False):
        ac["mode"] = "strict"
    if ac:
        body["agent_config"] = ac
    if getattr(a, "stealth", False):
        body["browser_profile"] = "stealth"
    cc = getattr(a, "proxy", None)
    if cc:
        body["proxy_config"] = {"enabled": True, "country_code": str(cc).upper()}
    prof = getattr(a, "profile", None)
    if prof:
        body["use_profile"] = True
        body["profile_id"] = str(prof)
    elif getattr(a, "use_profile", False):
        body["use_profile"] = True
    creds = _as_list(getattr(a, "credential", None))
    if creds or getattr(a, "vault", False):
        body["use_vault"] = True
        if creds:
            body["credential_item_ids"] = creds
    return body


def finish_tinyfish_agent(rid, max_wait):
    st = poll(lambda: api("tinyfish", "GET", f"{TF_AGENT}/runs/{rid}", timeout=60),
              lambda s: str(s.get("status", "")).upper() in ("COMPLETED", "FAILED", "CANCELLED"),
              max_wait, 5, f"tinyfish-agent:{rid}")
    status = str(st.get("status", "")).upper()
    if status != "COMPLETED":
        raise ProviderError("http", f"run {status}: {_err_text(json.dumps(st.get('error') or {}))}")
    res = st.get("result")
    if isinstance(res, dict) and str(res.get("status", "")).lower() in ("failure", "failed", "error"):
        raise ProviderError("empty", f"agent reported failure: {res.get('reason') or res.get('error') or res}")
    if res in (None, "", {}, []):
        raise ProviderError("empty", "agent returned no result")
    return {"result": res, "run": rid, "recording": st.get("video_url")}


def tinyfish_agent_run(url, goal, a):
    body = _agent_body(url, goal, a)
    ac = body.get("agent_config") or {}
    beta = [k for k in AGENT_BETA_KEYS if k in ac]
    if ac.get("max_steps"):
        NOTES.append(f"tinyfish agent: max_steps {ac['max_steps']} (~${ac['max_steps'] * AGENT_STEP_PRICE:.2f} "
                     f"step budget at ${AGENT_STEP_PRICE}/step)")
    try:
        r = api("tinyfish", "POST", f"{TF_AGENT}/automation/run-async", body=body, timeout=60)
    except ProviderError as e:
        if e.status == 403 and beta:
            raise ProviderError("unsupported", "agent_config mode/max_steps is beta-gated on this TinyFish account "
                                               "(enroll at agent.tinyfish.ai/beta or drop --max-steps/--strict): "
                                               + e.msg, 403)
        if e.status == 400 and body.get("output_schema") and "schema" in e.msg.lower():
            raise ProviderError("unsupported", "TinyFish rejected output_schema (400 before any step): " + e.msg, 400)
        raise
    if r.get("error") or not r.get("run_id"):
        raise ProviderError("http", f"could not start run: {_err_text(json.dumps(r.get('error') or r))}")
    return finish_tinyfish_agent(r["run_id"], _wait(a, 480))


def tinyfish_agent_runs(a):
    """List TinyAgent runs (GET /v1/runs); newest first. `a: status, goal, num, cursor, sort, owner`."""
    params = {"limit": _int_arg(getattr(a, "num", None), 1, 100) or 20,
              "sort_direction": (getattr(a, "sort", None) or "desc").strip().lower()}
    for k in ("status", "goal", "created_after", "created_before", "cursor", "owner"):
        v = getattr(a, k, None)
        if v:
            params[k] = str(v)
    r = api("tinyfish", "GET", f"{TF_AGENT}/runs", params=params, timeout=30)
    rows = [{"id": x.get("run_id"), "status": x.get("status"), "goal": x.get("goal") or "",
             "created_at": x.get("created_at")} for x in (r.get("data") or [])]
    nxt = (r.get("pagination") or {}).get("next_cursor")
    if nxt:
        NOTES.append(f"tinyfish agent runs: next cursor {nxt}")
    return rows


def cancel_tinyfish_agent(rid):
    r = api("tinyfish", "POST", f"{TF_AGENT}/runs/{rid}/cancel", timeout=30)
    status = r.get("status") or "?"
    return f"tinyfish-agent:{rid} -> {status}" + ("" if status == "CANCELLED" else f" ({r.get('message') or 'no change'})")


# ------------------------------------------------------------------- TinyFetch

def _fetch_body(urls, a) -> dict:
    proxy = getattr(a, "proxy", None)
    if proxy:
        cc = str(proxy).strip()
        if not re.fullmatch(r"[A-Za-z]{2}", cc):
            raise ProviderError("unsupported",
                                "tinyfish fetch: --proxy takes a 2-letter country code (e.g. US); "
                                "host:port is for context.dev")
        NOTES.append("tinyfish fetch: TinyFetch has no documented proxy option; --proxy was validated but not sent")
    fmt = (getattr(a, "fmt", None) or "markdown").strip().lower()
    if fmt not in ("markdown", "html", "json"):
        NOTES.append(f"tinyfish fetch: unknown format {fmt!r}; using markdown")
        fmt = "markdown"
    body = {"urls": list(urls), "format": fmt}
    if getattr(a, "fresh", False):
        body["ttl"] = 0
    inc = _selector_list(getattr(a, "include_selectors", None))
    exc = _selector_list(getattr(a, "exclude_selectors", None))
    if inc:
        body["include_selectors"] = inc
    if exc:
        body["exclude_selectors"] = exc
    if getattr(a, "links", False):
        body["links"] = True
    if getattr(a, "images", False):
        body["image_links"] = True
    if getattr(a, "iframes", False):
        body["iframe_links"] = True
    if getattr(a, "metadata", False):
        body["page_metadata"] = True
    ms = _int_arg(getattr(a, "per_url_timeout_ms", None), 1, TF_FETCH_MAX_TIMEOUT_MS)
    if ms:
        body["per_url_timeout_ms"] = ms
    if getattr(a, "validators", False):
        body["include_etag_and_last_modified"] = True
    cond = getattr(a, "if_modified", None)
    if cond:
        etag = lastmod = None
        if isinstance(cond, dict):
            etag = cond.get("etag") or cond.get("if_none_match")
            lastmod = cond.get("last_modified") or cond.get("if_modified_since")
        elif isinstance(cond, str):
            etag = cond.strip() or None
        if etag:
            body["if_none_match"] = str(etag)
        if lastmod:
            body["if_modified_since"] = str(lastmod)
        if etag or lastmod:
            body["include_etag_and_last_modified"] = True
        else:
            NOTES.append("tinyfish fetch: conditional request needs an ETag or a Last-Modified value; ignored")
    q = getattr(a, "question", None)
    if q:
        hl = {"query": str(q)[:2000]}
        sn = _int_arg(getattr(a, "snippets", None), 1, 20)
        if sn:
            hl["max_snippets"] = sn
        mc = _int_arg(getattr(a, "max_highlight_chars", None), 100, 20000)
        if mc:
            hl["max_characters"] = mc
        body["highlights"] = hl  # the question is actually answered now, instead of a purpose-only no-op
        body["purpose"] = str(q)[:2000]
        if fmt != "markdown":
            NOTES.append("tinyfish fetch: highlights require markdown; the requested format was ignored for -q")
            body["format"] = "markdown"
    return body


def _fetch_pages(r: dict, a) -> list:
    pages = []
    for x in (r.get("results") or []):
        content = x.get("text")
        if content is not None and not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        page = {"url": x.get("final_url") or x.get("url") or "", "title": x.get("title") or "",
                "content": content or ""}
        hl = x.get("highlights")
        if isinstance(hl, list):
            hl = sorted(hl, key=lambda h: h.get("rank") or 0)
            page["passages"] = [h.get("text") or "" for h in hl if h.get("text")]
        if x.get("not_modified"):
            page["not_modified"] = True
        for src, dst in (("links", "links"), ("image_links", "image_links"), ("iframe_links", "iframe_links"),
                         ("page_metadata", "metadata"), ("etag", "etag"), ("last_modified", "last_modified"),
                         ("description", "description"), ("author", "author"), ("language", "language"),
                         ("published_date", "published_date")):
            if x.get(src) is not None:
                page[dst] = x[src]
        um = x.get("unmatched_selectors")
        if um:
            NOTES.append(f"tinyfish fetch: selectors not matched on {page['url']}: {', '.join(um)}")
        pages.append(page)
    return pages


def _fetch_error(e: dict) -> ProviderError:
    code = (e or {}).get("error") or "no result"
    kind = FETCH_ERROR_KINDS.get(code, "empty")
    msg = str(code)
    if (e or {}).get("status"):
        msg += f" (HTTP {e['status']})"
    if (e or {}).get("unmatched_selectors"):
        msg += f"; unmatched: {', '.join(e['unmatched_selectors'])}"
    if (e or {}).get("candidate_selectors"):
        msg += f"; try: {', '.join(e['candidate_selectors'][:10])}"
    return ProviderError(kind, msg)


def _check_fetch_page(page: dict, asked: bool) -> None:
    if page.get("not_modified"):
        NOTES.append("tinyfish fetch: 304 Not Modified; the page is unchanged since the supplied validator")
        return
    if page.get("passages"):
        if page.get("content"):
            check_content(page["content"])
        return
    if asked and not page.get("content"):
        raise ProviderError("empty", "no highlight passages returned for the question "
                                    "(highlights can fail transiently; a retry is safe)")
    check_content(page.get("content") or "")


def _fetch_post(urls, a) -> dict:
    """POST one fetch batch; a 403 on highlights (beta-gated account) retries once without them."""
    body = _fetch_body(urls, a)
    try:
        return api("tinyfish", "POST", TF_FETCH, body=body, timeout=getattr(a, "timeout", None) or 150)
    except ProviderError as e:
        if e.status != 403 or not body.get("highlights"):
            raise
        # Highlights is a per-account beta: a non-enrolled account gets 403 for the whole request.
        NOTES.append("tinyfish fetch: highlights is not enabled for this account; retried with the full page")
        body.pop("highlights", None)
        return api("tinyfish", "POST", TF_FETCH, body=body, timeout=getattr(a, "timeout", None) or 150)


def tinyfish_fetch(url, a):
    r = _fetch_post([url], a)
    pages = _fetch_pages(r, a)
    if not pages:
        errs = r.get("errors") or [{}]
        raise _fetch_error(errs[0] if errs else {})
    page = pages[0]
    _check_fetch_page(page, bool(getattr(a, "question", None)))
    return page


def tinyfish_fetch_many(urls, a):
    """Fetch up to 10 URLs per request (the TinyFish batch max); one page dict per URL that succeeded."""
    urls = list(urls)
    step = 1 if getattr(a, "if_modified", None) else TF_FETCH_MAX_URLS  # conditional requests are single-URL only
    if len(urls) > TF_FETCH_MAX_URLS:
        NOTES.append(f"tinyfish fetch: {len(urls)} URLs sent in batches of {TF_FETCH_MAX_URLS}")
    pages, first_err = [], None
    asked = bool(getattr(a, "question", None))
    for i in range(0, len(urls), step):
        r = _fetch_post(urls[i:i + step], a)
        for e in (r.get("errors") or []):
            NOTES.append(f"tinyfish fetch: {(e or {}).get('url') or '?'}: {(e or {}).get('error') or 'error'}")
        for page in _fetch_pages(r, a):
            try:
                _check_fetch_page(page, asked)
            except ProviderError as e:
                first_err = first_err or e
                NOTES.append(f"tinyfish fetch: {page['url'] or '?'}: {e.msg}")
                continue
            pages.append(page)
    if not pages:
        raise first_err or ProviderError("empty", "no pages could be fetched")
    return pages


# ------------------------------------------------------------------ TinySearch

def tinyfish_search(a):
    dtype = {"news": "news", "papers": "research_paper"}.get(a.type, "web")
    params = {"query": a.query, "domain_type": dtype}
    inc, exc, dropped = _fit_domains(_as_list(getattr(a, "include", None)),
                                     _as_list(getattr(a, "exclude", None)))
    if dropped:
        NOTES.append(f"tinyfish search: include_domains + exclude_domains are capped at 1000 characters "
                     f"combined; dropped {dropped} domain(s)")
    if inc:
        params["include_domains"] = ",".join(inc)
    if exc:
        params["exclude_domains"] = ",".join(exc)
    if a.country:
        params["location"] = a.country.upper()
    if a.objective:
        params["purpose"] = a.objective[:2000]
    if dtype == "research_paper":
        if a.since:
            params["pub_year_min"] = a.since.year
        if a.until:
            params["pub_year_max"] = a.until.year
    elif a.since and a.since_rel and not a.until:
        params["recency_minutes"] = max(1, min(5256000, int((now_utc() - a.since).total_seconds() // 60)))
    else:
        if a.since:
            params["after_date"] = a.since.strftime("%Y-%m-%d")
        if a.until:
            params["before_date"] = a.until.strftime("%Y-%m-%d")
    results, page = [], 0
    while len(results) < a.num and page <= TF_SEARCH_MAX_PAGE:
        if page:
            params["page"] = page
        r = api("tinyfish", "GET", TF_SEARCH, params=params, timeout=a.timeout or 20)
        batch = r.get("results") or []
        for x in batch:
            extra = ""
            if dtype == "research_paper":
                bits = [", ".join((x.get("authors") or [])[:3]), x.get("venue") or "", str(x.get("year") or ""),
                        f"cited {x['cited_by_count']}" if x.get("cited_by_count") is not None else "",
                        f"pdf {x['pdf_url']}" if x.get("pdf_url") else ""]
                extra = " · ".join(b for b in bits if b)
            elif x.get("publisher"):
                extra = x["publisher"]
            results.append({"title": x.get("title") or "", "url": x.get("url") or "", "date": x.get("date") or "",
                            "snippet": x.get("snippet") or "", "extra": extra})
        if len(batch) < 5:
            break
        page += 1
    results = _cap(results, a.num)
    if not results:
        raise ProviderError("empty", "0 results")
    if len(results) < a.num and page > TF_SEARCH_MAX_PAGE:
        NOTES.append(f"tinyfish search: {len(results)} of {a.num} requested results (page 10 is the last)")
    return {"results": results, "mode": dtype}


# --------------------------------------------------------------- wallet/usage

def _usage_window(days: int):
    end = now_utc().date()
    start = max(dt.date(2026, 10, 1), end - dt.timedelta(days=days))
    return start.isoformat(), end.isoformat()


def usage():
    """Wallet balance, contract rates and 7-day Search/Fetch usage totals. Never raises; [] without a key."""
    lines = []
    try:
        w = api("tinyfish", "GET", f"{TF_AGENT}/wallet", timeout=20)
    except ProviderError as e:
        if e.kind in ("nokey", "auth"):
            return []
        if e.status == 404:
            lines.append("wallet: not enabled on this (legacy) account")
        else:
            lines.append(f"wallet: {e.kind} - {e.msg[:120]}")
        w = {}
    except Exception as e:  # noqa: BLE001 - account figures must never break `ws status`
        lines.append(f"wallet: {type(e).__name__}: {e}")
        w = {}
    if w.get("available_balance") is not None:
        lines.append(f"wallet balance: {w['available_balance']} {w.get('currency') or 'USD'}")
    rates = w.get("rates")
    if rates and isinstance(rates, (dict, list)):
        def flat(obj, prefix=""):
            out = {}
            items = obj.items() if isinstance(obj, dict) else enumerate(obj)
            for k, v in items:
                key = re.sub(r"[^a-z0-9]+", "_", f"{prefix}{k}".lower()).strip("_")
                if isinstance(v, dict):
                    price = next((v[pk] for pk in ("unit_price", "price", "amount", "value", "usd")
                                  if isinstance(v.get(pk), (int, float, str)) and str(v.get(pk)).strip() != ""), None)
                    if price is None:
                        out.update(flat(v, key + "_"))
                    else:
                        out[key] = (price, v.get("unit") or v.get("per"))
                elif isinstance(v, list):
                    for item in v:
                        if not isinstance(item, dict):
                            continue
                        name = item.get("product") or item.get("name") or item.get("meter") or item.get("sku")
                        price = next((item[pk] for pk in ("unit_price", "price", "amount", "value", "usd")
                                      if isinstance(item.get(pk), (int, float, str))
                                      and str(item.get(pk)).strip() != ""), None)
                        if name and price is not None:
                            nkey = re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")
                            out[nkey] = (price, item.get("unit") or item.get("per"))
                elif isinstance(v, (int, float, str)) and str(v).strip() != "":
                    out[key] = (v, None)
            return out

        def find(keys, wanted, used):
            for cand in wanted:
                if cand in keys and cand not in used:
                    return cand
            for k in keys:
                if k in used:
                    continue
                tokens = set(k.split("_"))
                if any(set(cand.split("_")) <= tokens for cand in wanted):
                    return k
            return None

        flat_rates = flat(rates)
        meters = (
            ("agent", ("run_web_automation", "agent_step", "agent", "web_automation"), "step"),
            ("browser", ("create_browser_session", "browser_minute", "browser", "browser_session"), "min"),
            ("fetch", ("fetch_url", "fetch", "fetch_content", "tinyfetch"), "url"),
            ("search", ("search_query", "search", "tinysearch"), "query"),
            ("research deep", ("research_deep", "deep_research", "research_deep_run", "deep"), "run"),
            ("research max", ("research_max", "max_research", "research_max_run", "max"), "run"),
            ("set row", ("dataset_row", "set_row", "dataset", "tiny_set", "row"), "row"),
            ("monitor run", ("monitor_run", "create_monitor", "monitor", "tiny_monitor"), "run"),
        )
        used, bits = set(), []
        for label, keys, unit in meters:
            key = find(flat_rates, keys, used)
            if not key:
                continue
            used.add(key)
            price, shown_unit = flat_rates[key]
            try:
                price = f"{float(price):g}"
            except (TypeError, ValueError):
                price = str(price)
            bits.append(f"{label} {price}/{shown_unit or unit}")
        if bits:
            line = "rates: " + ", ".join(bits)
            lines.append(line[:300] + ("…" if len(line) > 300 else ""))
    start, end = _usage_window(7)
    for product in ("search", "fetch"):
        try:
            u = api("tinyfish", "GET", f"{TF_AGENT}/usage",
                    params={"product": product, "start_date": start, "end_date": end}, timeout=20)
            lines.append(f"{product} units {start}..{end}: {u.get('total_units')}")
        except ProviderError as e:
            if e.status == 503 or "SERVICE_BUSY" in e.msg.upper():
                lines.append(f"{product} usage: SERVICE_BUSY (503)")
            else:
                lines.append(f"{product} usage: {e.kind} - {e.msg[:100]}")
        except Exception as e:  # noqa: BLE001
            lines.append(f"{product} usage: {type(e).__name__}: {e}")
    return lines


def tinyfish_agent(url, goal, a):
    """Uniform agent adapter: (url, raw goal, args). The schema goes in the native output_schema field."""
    return tinyfish_agent_run(url, goal, a)


CAPS = {
    "search": tinyfish_search,
    "fetch": tinyfish_fetch,
    "agent": tinyfish_agent,
    "research": tinyfish_research,
}


# job-handle prefix -> (op, finisher(id, max_wait))
JOBS = {
    "tinyfish-research": ("research", finish_tinyfish_research),
    "tinyfish-agent": ("agent", finish_tinyfish_agent),
}


# job-handle prefix -> cancel(id) -> str (for `ws job --cancel`)
CANCEL = {
    "tinyfish-research": cancel_tinyfish_research,
    "tinyfish-agent": cancel_tinyfish_agent,
}


# adapters used instead of the keyed ones when the key is missing or the account is out of credits
KEYLESS = {}
