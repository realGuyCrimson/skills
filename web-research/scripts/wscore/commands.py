"""wscore.commands: the everyday `ws` command layer (cmd_* functions and the argparse parser)."""


from __future__ import annotations

from .core import *  # noqa: F401,F403
from .registry import *  # noqa: F401,F403


TYPED_SEARCH = ("news", "code", "papers", "people", "company")  # served by the base `search` adapter via a.type


def search_op(t: str) -> str:
    """The chain a search type uses. Typed searches get their own tuned chain (search_news, ...) even though the
    base `search` adapters serve them (they branch on a.type); images, podcasts and law have their own adapters."""
    return "search" if t == "web" else f"search_{t}"


def parse_country_codes(value) -> list:
    """Comma list of 2-letter country codes -> lowercased, de-duplicated list. Raises ValueError on a bad code."""
    parts = [str(x) for x in value] if isinstance(value, (list, tuple)) else str(value).split(",")
    codes = []
    for part in parts:
        code = part.strip().lower()
        if not code:
            continue
        if not re.fullmatch(r"[a-z]{2}", code):
            raise ValueError(f"countries: {part.strip()!r} is not a 2-letter country code (e.g. us,gb,in)")
        if code not in codes:
            codes.append(code)
    if not codes:
        raise ValueError("countries: give at least one 2-letter code (e.g. us,gb,in)")
    return codes


def _countries_arg(s):
    try:
        return parse_country_codes(s)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def _normalize_countries(v):
    if v in (None, "", []):
        return None
    return parse_country_codes(v)


class _FindTargetAction(argparse.Action):
    """`find` positional: the URL for kind `price` (a.url), query words for the other kinds (a.query)."""

    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, "kind", None) == "price":
            if len(values) != 1:
                parser.error("find price takes a single URL")
            namespace.url = values[0]
        else:
            namespace.query = values


def as_of_order(a) -> list:
    """--as-of runs on the search_as_of chain only (each provider there honours a.as_of)."""
    chain = chain_for("search_as_of")
    order = [p for p in build_order("search_as_of", a.provider, a.only) if p in chain]
    wanted = [p.strip().lower() for p in (a.provider or "").split(",") if p.strip()]
    dropped = [p for p in wanted if p not in chain]
    if dropped:
        NOTES.append(f"--as-of runs on {', '.join(chain)} only; dropped {', '.join(dropped)}")
    return order or list(chain)


def _search_privacy_order(op: str, order: list, a) -> list:
    """--zdr / --anon are Firecrawl search options: restrict to it, or die before any provider sees the query."""
    flags = [f for f in ("zdr", "anon") if getattr(a, f, False)]
    if not flags:
        return order
    label = "/".join("--" + f for f in flags)
    # Firecrawl's developer (-t code) and paper indexes take no privacy option either.
    if op in ("search_images", "search_law", "search_code") or getattr(a, "papers_index", False):
        die(f"search {label} is not supported for this search type; no request was sent")
    if "firecrawl" not in order:
        die(f"search {label} is honoured only by firecrawl, which is not in the requested providers "
            f"({', '.join(order) or 'none'}); no request was sent")
    reason = unavailable_reason("firecrawl", op)
    if reason:
        die(f"search {label} is honoured only by firecrawl, which is unavailable ({reason[1]}); no request was sent")
    if order != ["firecrawl"]:
        NOTES.append(f"search: {label} is honoured only by firecrawl; other providers were skipped")
    return ["firecrawl"]


def cmd_search(a):
    a.query = " ".join(a.query).strip()
    if not a.query:
        die("empty query")
    a.since_raw, a.since = a.since, parse_when(a.since)
    a.until_raw, a.until = a.until, parse_when(a.until)
    a.since_rel = bool(a.since_raw and REL_RE.match(a.since_raw))
    a.as_of = parse_when(a.as_of)
    a.include, a.exclude = domains(a.include), domains(a.exclude)
    a.schema = load_json_arg(a.schema, "schema")
    if a.snippet_chars is None:
        a.snippet_chars = 4000 if a.content == "text" else 600
    op = search_op(a.type)
    if a.as_of:
        if a.type in ("images", "podcasts", "law"):
            die(f"--as-of works for text searches (web, news, code, papers, people, company), not -t {a.type}")
        order, adapters = as_of_order(a), SEARCH
    else:
        order = build_order(op, a.provider, a.only)
        adapters = SEARCH if (op == "search" or a.type in TYPED_SEARCH) else OPS.get(op) or {}
    order = _search_privacy_order(op, order, a)

    if a.multi:
        return multi_search(a, op, order, adapters)

    def call(p, fn):
        return fn(a)

    try:
        p, res, attempts, secs = run_chain(op, order, adapters, call)
    except AllFailed as e:
        print_all_failed(op, e.attempts, a.json)
    if a.json:
        return emit_json(op, p, attempts, res)
    print_header(f'{op} "{a.query}"', p, secs, attempts, f"{res.get('mode', '')} · {len(res['results'])} results")
    if res.get("synthesis"):
        print("\n## Synthesis\n" + str(res["synthesis"]).strip() + "\n\n## Sources")
    print()
    print_results(res["results"], a)


def multi_search(a, op, order, adapters=None):
    adapters = SEARCH if adapters is None else adapters
    avail = [p for p in order if p in adapters and not unavailable_reason(p, op)]
    if not avail:
        print_all_failed(op, [(p, *(unavailable_reason(p, op) or ("unsupported", "-"))) for p in order], a.json)
    per, attempts = {}, []
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=len(avail)) as ex:
        futs = {ex.submit(adapters[p], a): p for p in avail}
        for f in cf.as_completed(futs):
            p = futs[f]
            try:
                per[p] = f.result()["results"]
            except ProviderError as e:
                msg = e.msg
                if e.kind == "exhausted" and p != "keenable":
                    msg = f"out of credits; paused until {mark_exhausted(pause_scope(p, op), e.msg, getattr(e, 'window_seconds', None))}"
                attempts.append((p, e.kind, msg))
            except Exception as e:
                attempts.append((p, "error", f"{type(e).__name__}: {e}"))
    if not per:
        print_all_failed(op, attempts, a.json)
    scores, items = {}, {}
    for p, results in per.items():
        for rank, r in enumerate(results, 1):
            k = norm_url(r["url"])
            scores[k] = scores.get(k, 0.0) + 1.0 / (60 + rank)
            if k not in items:
                items[k] = dict(r, found_by=[p])
            else:
                items[k]["found_by"].append(p)
                if len(r.get("snippet") or "") > len(items[k].get("snippet") or ""):
                    items[k]["snippet"] = r["snippet"]
    merged = [items[k] for k in sorted(scores, key=lambda k: -scores[k])][: max(a.num * 2, 10)]
    if a.json:
        return emit_json(op, "+".join(per), attempts, {"results": merged})
    print_header(f'{op} "{a.query}" (multi)', "+".join(per), time.time() - t0, attempts,
                 f"{len(merged)} merged results")
    print()
    print_results(merged, a, show_found_by=True)


FETCH_MANY = {"keenable": "keenable_fetch_many", "tinyfish": "tinyfish_fetch_many"}

# fetch adapters that actually send a.zdr / a.redact_pii to their provider (only Firecrawl scrape does).
FETCH_PRIVACY_FLAGS = {"firecrawl": frozenset(("zdr", "redact_pii"))}


def _fetch_privacy_order(order: list, a) -> list:
    """Restrict fetch to adapters that honour every privacy flag set; never fall back or go keyless."""
    flags = [f for f in ("zdr", "redact_pii") if getattr(a, f, False)]
    if not flags:
        return order
    label = "/".join("--" + f.replace("_", "-") for f in flags)
    eligible = [p for p in order if all(f in FETCH_PRIVACY_FLAGS.get(p, ()) for f in flags)]
    keep = [p for p in eligible if p in FETCH and not unavailable_reason(p, "fetch")]
    if not eligible:
        supporters = sorted(p for p, fs in FETCH_PRIVACY_FLAGS.items() if all(f in fs for f in flags))
        die(f"fetch {label} needs a provider that honours it ({', '.join(supporters) or 'none'}); "
            f"the requested chain does not include one ({', '.join(order) or 'empty'})")
    if not keep:
        why = []
        for p in eligible:
            reason = unavailable_reason(p, "fetch") or ("no fetch adapter", "-")
            why.append(f"{p}: {reason[1]}")
        die(f"fetch {label} needs {' and '.join(flags)}, but no provider that honours it is available "
            f"({'; '.join(why)}); no request was sent")
    dropped = [p for p in order if p not in keep]
    NOTES.append(f"fetch: {label} is honoured only by {', '.join(keep)}"
                 + (f"; skipped {', '.join(dropped)}" if dropped else ""))
    return keep


def fetch_many(order, urls, a):
    """Use a provider's batch helper when the whole list goes to one provider that has one; else None."""
    if len(urls) < 2 or len(order) != 1:
        return None
    p = order[0]
    name = FETCH_MANY.get(p)
    fn = getattr(MODULES.get(p), name, None) if name else None
    if not fn or unavailable_reason(p, "fetch"):
        return None
    t0 = time.time()
    try:
        pages = fn(urls, a)
    except ProviderError as e:
        return [(u, None, None, [(p, e.kind, e.msg)], 0.0, "failed") for u in urls]
    exact = {pg.get("url"): pg for pg in pages if pg.get("url")}
    loose = {norm_url(pg.get("url") or ""): pg for pg in pages if pg.get("url")}
    outs, secs = [], time.time() - t0
    for u in urls:
        pg = exact.get(u) or loose.get(norm_url(u))
        if pg is None:
            outs.append((u, None, None, [(p, "empty", "no page returned for this URL")], secs, "failed"))
        elif pg.get("error"):
            e = pg["error"]
            outs.append((u, None, None, [(p, e.get("kind") or "http", e.get("message") or "fetch failed")], secs, "failed"))
        else:
            outs.append((u, p, pg, [], secs, None))
    return outs


def cmd_fetch(a):
    order = build_order("fetch", a.provider, a.only)
    a.urls = [u if re.match(r"^https?://", u, re.I) else "https://" + u for u in a.urls]
    if getattr(a, "advanced", False):
        # Only Parallel Extract honours a.advanced; never fall through to a provider that silently ignores it.
        if "parallel" not in order:
            die("--advanced is only supported by parallel (Parallel Extract advanced mode), and parallel is not "
                "in the requested fetch providers; add -p parallel or drop --advanced")
        if any(p != "parallel" for p in order):
            NOTES.append("--advanced is parallel-only; other fetch providers were skipped")
        order = ["parallel"]
    order = _fetch_privacy_order(order, a)

    def one(url):
        try:
            p, res, attempts, secs = run_chain("fetch", order, FETCH, lambda p, fn: fn(url, a))
            return url, p, res, attempts, secs, None
        except AllFailed as e:
            return url, None, None, e.attempts, 0.0, "failed"

    outs = fetch_many(order, a.urls, a)
    if outs is None:
        with cf.ThreadPoolExecutor(max_workers=min(4, len(a.urls))) as ex:
            outs = list(ex.map(one, a.urls))

    if a.json:
        print(json.dumps([{"url": u, "ok": p is not None, "provider": p,
                           "attempts": [{"provider": x, "kind": k, "message": m} for x, k, m in att],
                           "data": res} for u, p, res, att, _, _ in outs], ensure_ascii=False, indent=1))
        sys.exit(0 if any(o[1] for o in outs) else 2)

    any_ok = False
    for i, (url, p, res, attempts, secs, err) in enumerate(outs):
        if i:
            print("\n" + "=" * 80 + "\n")
        if err:
            print(f"# fetch FAILED for {url}")
            for x, kind, msg in attempts:
                print(f"#   {x}: {kind} - {msg[:200]}")
            print("# -> try the native WebFetch tool, `--stealth`/`--wait 3000`, or `ws.py agent` for interactive pages")
            continue
        any_ok = True
        print_header(f"fetch {res.get('url') or url}", p, secs, attempts)
        if res.get("title"):
            print(f"# title: {collapse(res['title'])}")
        content = res.get("content") or ""
        if a.save and content:
            path = save_page(a.save, res.get("url") or url, res.get("title") or "", p, content)
            print(f"# saved full page ({len(content):,} chars) -> {path}")
        print()
        if res.get("answer"):
            ans = res["answer"] if isinstance(res["answer"], str) else json.dumps(res["answer"], ensure_ascii=False, indent=1)
            print(f"## Answer (generated by {p} from the page)\n{ans.strip()}\n")
        if res.get("passages"):
            print("## Relevant passages (verbatim)")
            for ps in res["passages"]:
                print("- " + ps.strip().replace("\n", "\n  "))
            print()
        if a.question and (res.get("answer") or res.get("passages")):
            print("(full page omitted; rerun without --question to read it)")
        elif a.save:
            print(clip(content, min(a.max_chars or 1500, 1500)))
        else:
            print(clip(content, a.max_chars))
    for n in dict.fromkeys(NOTES):
        print(f"# note: {n}")
    sys.exit(0 if any_ok else 2)


def cmd_similar(a):
    a.include, a.exclude = domains(a.include), domains(a.exclude)
    a.since = parse_when(a.since)
    a.content, a.snippet_chars = "highlights", 600
    try:
        p, res, attempts, secs = run_chain("similar", build_order("similar", a.provider, a.only),
                                           OPS["similar"], lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("similar", e.attempts, a.json)
    if a.json:
        return emit_json("similar", p, attempts, res)
    print_header(f"similar {a.url}", p, secs, attempts, f"{len(res['results'])} results")
    print()
    print_results(res["results"], a)


def cmd_answer(a):
    a.question = " ".join(a.question).strip()
    a.schema = load_json_arg(a.schema, "schema")
    try:
        p, res, attempts, secs = run_chain("answer", build_order("answer", a.provider, a.only),
                                           OPS["answer"],
                                           lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("answer", e.attempts, a.json)
    if a.json:
        return emit_json("answer", p, attempts, res)
    print_header(f'answer "{a.question}"', p, secs, attempts, "partial" if res.get("partial") else "")
    ans = res["answer"]
    print()
    print(ans.strip() if isinstance(ans, str) else json.dumps(ans, ensure_ascii=False, indent=1))
    if res.get("citations"):
        print("\n## Sources")
        for i, c in enumerate(res["citations"], 1):
            print(f"[{i}] {collapse(c.get('title')) + ' - ' if c.get('title') else ''}{c.get('url')}")


def cmd_map(a):
    try:
        p, res, attempts, secs = run_chain("map", build_order("map", a.provider, a.only),
                                           OPS["map"],
                                           lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("map", e.attempts, a.json)
    if a.json:
        return emit_json("map", p, attempts, res)
    print_header(f"map {a.url}", p, secs, attempts, f"{len(res)} urls")
    print()
    for x in res:
        print(x["url"] + (f"  — {collapse(x['title'])}" if x.get("title") else ""))


def cmd_crawl(a):
    a.include_paths = [s for s in (a.include_paths or "").split(",") if s.strip()]
    a.exclude_paths = [s for s in (a.exclude_paths or "").split(",") if s.strip()]
    try:
        p, pages, attempts, secs = run_chain("crawl", build_order("crawl", a.provider, a.only),
                                             OPS["crawl"],
                                             lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("crawl", e.attempts, a.json)
    except JobPending as e:
        print_pending(e, a.json)
    output_pages("crawl", a.url, p, pages, attempts, secs, a)


def cmd_agent(a):
    a.schema = load_json_arg(a.schema, "schema")
    url = a.url if re.match(r"^https?://", a.url, re.I) else "https://" + a.url
    adapters = {p: (lambda fn=fn: fn(url, a.goal, a)) for p, fn in OPS["agent"].items()}
    try:
        p, res, attempts, secs = run_chain("agent", build_order("agent", a.provider, a.only), adapters,
                                           lambda p, fn: fn())
    except AllFailed as e:
        print_all_failed("agent", e.attempts, a.json)
    except JobPending as e:
        print_pending(e, a.json)
    if a.json:
        return emit_json("agent", p, attempts, res)
    print_header(f"agent {url}", p, secs, attempts, "partial" if res.get("partial") else "")
    if res.get("recording"):
        print(f"# recording: {res['recording']}")
    print()
    r = res["result"]
    print(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, indent=1))


def cmd_interact(a):
    url = a.url if re.match(r"^https?://", a.url, re.I) else "https://" + a.url
    adapters = {p: (lambda fn=fn: fn(url, a.goal, a)) for p, fn in OPS["interact"].items()}
    try:
        p, res, attempts, secs = run_chain("interact", build_order("interact", a.provider, a.only), adapters,
                                           lambda p, fn: fn())
    except AllFailed as e:
        print_all_failed("interact", e.attempts, a.json)
    except JobPending as e:
        print_pending(e, a.json)
    if a.json:
        return emit_json("interact", p, attempts, res)
    print_header(f"interact {url}", p, secs, attempts, "partial" if res.get("partial") else "")
    print()
    r = res["result"]
    print(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, indent=1))


def print_find_results(results: list, a):
    """Numbered list for the `find` verticals: name/title, price or rating, address, url, snippet."""
    for i, r in enumerate(results, 1):
        name = collapse(r.get("name") or r.get("title") or r.get("summary")) or "(untitled)"
        print(f"[{i}] {name}")
        meta = []
        price = r.get("price")
        if price not in (None, ""):
            currency = str(r.get("currency") or "").strip()
            meta.append(f"{currency} {price}".strip())
        if r.get("rating") not in (None, ""):
            meta.append(f"rating {r['rating']}")
        if r.get("airline"):
            meta.append(str(r["airline"]))
        if r.get("stops") not in (None, ""):
            meta.append(f"{r['stops']} stop{'s' if r['stops'] != 1 else ''}")
        if r.get("duration") not in (None, ""):
            meta.append(f"{r['duration']} min")
        if r.get("address"):
            meta.append(str(r["address"]))
        if r.get("extra"):
            meta.append(str(r["extra"]))
        if meta:
            print("    " + " · ".join(meta))
        if r.get("url"):
            print(f"    {r['url']}")
        s = collapse(r.get("snippet") or "")
        if s:
            n = getattr(a, "snippet_chars", None) or 320
            print("    " + (s if len(s) <= n else s[:n] + " …"))
        print()


def cmd_find(a):
    kind = a.kind
    if kind == "price":
        url = getattr(a, "url", None)
        if not url:
            q = getattr(a, "query", None)
            if isinstance(q, (list, tuple)):
                q = " ".join(q)
            url = (q or "").strip()
        if not url:
            die("find price needs a URL")
        a.url = url
        raw_countries = getattr(a, "countries", None)
        country = getattr(a, "country", None)
        if raw_countries is not None and country is not None:
            die("find price: give --countries or --country, not both")
        try:
            if country is not None:
                a.countries = parse_country_codes(country)
            else:
                a.countries = _normalize_countries(raw_countries)
        except ValueError as e:
            die(str(e))
        a.fresh = bool(getattr(a, "fresh", False))
        label = f"price {url}"
    else:
        a.query = " ".join(a.query).strip()
        if not a.query:
            die("empty query")
        label = f'{kind} "{a.query[:80]}"'
    a.fast = getattr(a, "fast", False)
    a.deep = getattr(a, "deep", False)
    a.include, a.exclude = domains(getattr(a, "include", None)), domains(getattr(a, "exclude", None))
    adapters = OPS.get(kind) or {}
    try:
        p, res, attempts, secs = run_chain(kind, build_order(kind, a.provider, a.only), adapters,
                                           lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed(kind, e.attempts, a.json)
    except JobPending as e:
        print_pending(e, a.json)
    if a.json:
        return emit_json(kind, p, attempts, res)
    if kind == "rich":
        print_header(f'rich "{a.query[:80]}"', p, secs, attempts, res.get("kind", ""))
        print()
        if res.get("text"):
            print(str(res["text"]).strip() + "\n")
        print(json.dumps(prune(res.get("data")), ensure_ascii=False, indent=1))
        return
    results = res.get("results") or []
    mode = res.get("mode") or ""
    print_header(label, p, secs, attempts, f"{mode + ' · ' if mode else ''}{len(results)} results")
    print()
    print_find_results(results, a)


def research_estimate(p: str, a) -> str:
    """One-line cost estimate for `--effort ultra|max`; unknown providers say so instead of guessing."""
    effort = (getattr(a, "effort", None) or "").strip().lower()
    budget = getattr(a, "budget_usd", None)
    if p == "exa" and effort == "ultra":
        if budget in (None, ""):
            return "ultra needs --budget; the cap is the cost"
        try:
            cap = min(max(float(budget), 1.0), 100.0)
        except (TypeError, ValueError):
            return "ultra needs a numeric --budget"
        return f"ultra capped at ${cap:g} (the cap is the cost)"
    if p == "tinyfish":
        price = 3.0 if effort == "max" else 2.0
        return f"{'max' if effort == 'max' else 'deep'} run about ${price:g}"
    if p == "context":
        return "ultra about $0.30"
    return "cost not estimated"


def research_cost_gate(a):
    """ultra/max starts a real-money job: refuse without --yes (dry-run still prints the request)."""
    effort = (getattr(a, "effort", None) or "").strip().lower()
    if effort not in ("ultra", "max") or getattr(a, "yes", False) or dry_run():
        return
    order = [p for p in build_order("research", getattr(a, "provider", None), getattr(a, "only", False))
             if p in RESEARCH]
    print(f"error: research --effort {effort} starts a real-money job; no provider was called.", file=sys.stderr)
    for p in order:
        print(f"  {p}: {research_estimate(p, a)}", file=sys.stderr)
    print("pass --yes to proceed.", file=sys.stderr)
    sys.exit(2)


def cmd_research(a):
    a.query = " ".join(a.query).strip()
    research_cost_gate(a)
    a.schema = load_json_arg(a.schema, "schema")
    a.include, a.exclude = domains(a.include), domains(a.exclude)
    try:
        p, res, attempts, secs = run_chain("research", build_order("research", a.provider, a.only), RESEARCH,
                                           lambda p, fn: fn(a))
    except AllFailed as e:
        print_all_failed("research", e.attempts, a.json)
    except JobPending as e:
        print_pending(e, a.json)
    print_research(p, res, attempts, secs, a, f'research "{a.query[:80]}"')


def cmd_job(a):
    kind, _, jid = a.handle.partition(":")
    if jid and not re.match(r"^[A-Za-z0-9_.:-]+$", jid):
        die(f"job handle {a.handle!r}: the id may only contain letters, digits and _ . : -")
    if getattr(a, "cancel", False):
        fn = CANCEL.get(kind)
        if not fn:
            die(f"no cancel route for {kind!r}; cancelable: {', '.join(CANCEL) or 'none'}")
        if not jid:
            die(f"job handle needs an id: {kind}:<id>")
        try:
            print(fn(jid))
        except ProviderError as e:
            die(f"{a.handle}: {e.kind} - {e.msg}", 2)
        return
    finishers = JOBS
    if kind not in finishers or not jid:
        die(f"unknown job handle {a.handle!r}; expected one of: {', '.join(k + ':<id>' for k in finishers)}")
    op, fin = finishers[kind]
    p = kind.split("-")[0]
    t0 = time.time()
    try:
        res = fin(jid, a.max_wait)
    except JobPending as e:
        print_pending(e, a.json)
    except ProviderError as e:
        die(f"{a.handle}: {e.kind} - {e.msg}", 2)
    if op == "research":
        print_research(p, res, [], time.time() - t0, a, f"job {a.handle}")
    elif op == "crawl":
        a.save, a.max_chars = getattr(a, "save", None), getattr(a, "max_chars", 4000)
        output_pages("crawl", a.handle, p, res, [], time.time() - t0, a)
    else:
        if a.json:
            return emit_json(op, p, [], res)
        print_header(f"job {a.handle}", p, time.time() - t0, [])
        r = res["result"]
        print(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, indent=1))


def cmd_status(a):
    st = _load_state().get("exhausted", {})
    print(f"skill dir : {SKILL_DIR}")
    print(f".env      : {ENV_FILE} ({'found' if ENV_FILE.exists() else 'MISSING'})")
    if cfg("WS_EU").strip().lower() in ("1", "true", "yes", "on"):
        print("WS_EU     : 1 (EU endpoints where a provider has one: exa, parallel)")
    print()
    print(f"{'provider':<10} {'key':<10} status")
    for p in PROVIDERS:
        key = cfg(KEY_VARS[p])
        shown = (key[:4] + "…") if key else "-"
        notes = []
        for scope, rec in st.items():
            if scope == p or scope.startswith(p + ":"):
                active = paused(scope)
                notes.append(f"{scope} {'PAUSED until ' + rec['until'] if active else 'was paused (expired)'}")
        if not key:
            keyless = sorted(op for op, tbl in KEYLESS_OPS.items() if p in tbl)
            if p == "keenable":
                notes.append("keyless mode" if keyless_ok() else "disabled (no key, keyless off)")
            elif keyless:
                notes.append(f"keyless mode ({', '.join(keyless)} only)")
            else:
                notes.append(f"skipped (set {KEY_VARS[p]})")
        print(f"{p:<10} {shown:<10} {'; '.join(notes) or 'ready'}")
    print("\nprovider order per command (first available wins, then fallback):")
    for op in DEFAULT_CHAINS:
        tag = " (overridden in .env)" if cfg("WS_CHAIN_" + op.upper()) else ""
        print(f"  {op:<15} {' > '.join(chain_for(op))}{tag}")
    if getattr(a, "usage", False):
        print("\nlive account figures:")
        shown_any = False
        for p in PROVIDERS:
            fn = USAGE.get(p)
            if not fn:
                continue
            try:
                lines = fn() or []
            except ProviderError as e:
                lines = [f"{p}: usage failed ({e.kind}: {e.msg[:150]})"]
            except Exception as e:  # a usage endpoint must never break `status`
                lines = [f"{p}: usage failed ({type(e).__name__}: {e})"]
            for line in lines:
                if not line.startswith(p):
                    line = f"{p}: {line}"
                print("  " + line)
                shown_any = True
        if not shown_any:
            print("  (no provider reported account figures)")


def cmd_reset(a):
    cleared = clear_exhausted(a.provider_name)
    print("cleared: " + (", ".join(cleared) if cleared else "nothing was paused"))


def cmd_test(a):
    names = a.providers or list(PROVIDERS)
    ns = argparse.Namespace(query="capital of France", num=2, type="web", include=[], exclude=[], since=None,
                            until=None, since_rel=False, as_of=None, country=None, content="none", fast=True,
                            deep=False, objective=None, timeout=45, snippet_chars=200)
    for p in names:
        if p not in PROVIDERS:
            print(f"{p:<10} unknown provider")
            continue
        fn = SEARCH.get(p)
        tag = ""
        if not has_key(p) and p != "keenable":
            keyless = KEYLESS_OPS.get("search", {}).get(p)
            if not keyless:
                print(f"{p:<10} SKIP   no {KEY_VARS[p]} in .env")
                continue
            fn, tag = keyless, " (keyless)"
        if not fn:
            print(f"{p:<10} SKIP   no search capability")
            continue
        t0 = time.time()
        try:
            res = fn(ns)
            first = res["results"][0]["url"] if res["results"] else "-"
            print(f"{p:<10} OK     {time.time() - t0:5.1f}s  {res.get('mode', '')}{tag}  first hit: {first}")
        except ProviderError as e:
            extra = ""
            if e.kind == "exhausted" and p != "keenable":
                extra = f" -> paused until {mark_exhausted(pause_scope(p, 'search'), e.msg, getattr(e, 'window_seconds', None))}"
            print(f"{p:<10} FAIL   {e.kind}: {e.msg[:160]}{extra}{tag}")
        except Exception as e:
            print(f"{p:<10} ERROR  {type(e).__name__}: {e}{tag}")
    for n in dict.fromkeys(NOTES):
        print(f"note: {n}")


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-p", "--provider", help="put these providers first (comma list); the default chain follows")
    common.add_argument("--only", action="store_true", help="no fallback: use only --provider (or the chain without extras)")
    common.add_argument("--json", action="store_true", help="machine-readable output")
    common.add_argument("--timeout", type=float, help="per-request timeout in seconds")

    ap = argparse.ArgumentParser(prog="ws.py", description="Multi-provider web search / fetch / research router.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="Run 'ws.py <command> -h' for command options. Provider order per command: 'ws.py status'.")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    s = sub.add_parser("search", parents=[common],
                       help="web search (types: web, news, code, papers, people, company, images, podcasts, law)")
    s.add_argument("query", nargs="+")
    s.add_argument("-t", "--type", default="web",
                   choices=["web", "news", "code", "papers", "people", "company", "images", "podcasts", "law"])
    s.add_argument("-n", "--num", type=int, default=8)
    s.add_argument("--include", help="only these domains (comma list)")
    s.add_argument("--exclude", help="drop these domains (comma list)")
    s.add_argument("--since", help="published after: 24h, 7d, 2w, 3m, 1y or YYYY-MM-DD")
    s.add_argument("--until", help="published before (same formats)")
    s.add_argument("--country", help="2-letter country code for localized results")
    s.add_argument("--content", default="highlights", choices=["highlights", "text", "none"],
                   help="per-result text: query-relevant highlights (default), page text, or none")
    s.add_argument("--fast", action="store_true",
                   help="lowest latency (exa lite, parallel turbo, tavily fast, keenable realtime)")
    s.add_argument("--deep", action="store_true",
                   help="exa deep search: iterative search + synthesis; parallel advanced mode; tavily advanced (2 credits)")
    s.add_argument("--mode", choices=["turbo", "fast", "basic", "advanced"], dest="mode",
                   help="parallel search mode (overrides --fast/--deep; basic is the default)")
    s.add_argument("--objective", help="the larger goal this search serves (exa/parallel objective, tinyfish purpose)")
    s.add_argument("--alt-query", action="append", dest="alt_query", metavar="Q",
                   help="extra short keyword query, repeatable (parallel uses up to 3 in total; others ignore it)")
    s.add_argument("--as-of", dest="as_of",
                   help="point-in-time: search the index as it stood then (exa, parallel, keenable)")
    s.add_argument("--multi", action="store_true", help="query every available provider in parallel and merge (RRF)")
    s.add_argument("--snippet-chars", type=int, help="max chars per result (default 600, or 4000 with --content text)")
    s.add_argument("--schema", help="JSON Schema for a structured synthesis (exa; inline JSON or @file.json)")

    g = s.add_argument_group("filters, freshness and localization")
    g.add_argument("--safesearch", choices=["off", "moderate", "strict"], help="safe-search filter (brave, tavily)")
    g.add_argument("--moderation", choices=["moderate", "strict"], help="keenable content moderation")
    g.add_argument("--language", metavar="ISO", help="result language (brave search_lang, tavily, firecrawl)")
    g.add_argument("--filter-by-language", action="store_true", dest="filter_by_language",
                   help="tavily: drop results in other languages")
    g.add_argument("--max-age-hours", type=int, dest="max_age_hours",
                   help="serve index copies no older than N hours (0 = live)")
    g.add_argument("--time-range", choices=["day", "week", "month", "year"], dest="time_range",
                   help="tavily coarse date range (overrides --since/--until)")
    g.add_argument("--chunks-per-source", type=int, dest="chunks_per_source", help="tavily: chunks kept per result")
    g.add_argument("--no-cards", action="store_true", dest="no_cards", help="keenable: disable rich cards")
    g.add_argument("--session-id", dest="session_id", help="session or attribution id where the API takes one")
    g.add_argument("--include-prefer", action="store_true", dest="include_prefer",
                   help="tavily: rank --include domains instead of restricting to them")
    g.add_argument("--meta", action="store_true", help="brave: add source metadata (site name) to each result")
    g.add_argument("--dynamic", action="store_true",
                   help="no-op, kept for compatibility (exa dynamic highlights are now the default)")
    g.add_argument("--goggle", action="append", dest="goggles", metavar="URL",
                   help="brave goggle URL or inline rule, repeatable (up to 3)")
    g.add_argument("--location", metavar="PLACE", help="firecrawl: location used for geo-ranked results")

    g = s.add_argument_group("local recall (brave)")
    g.add_argument("--lat", type=float, help="latitude for local results")
    g.add_argument("--lon", type=float, help="longitude for local results")
    g.add_argument("--city", help="city name for local recall")

    g = s.add_argument_group("code search (firecrawl developer index)")
    g.add_argument("--repo", action="append", metavar="OWNER/REPO", help="restrict to these repositories, repeatable")
    g.add_argument("--code-lang", dest="lang_filter", metavar="LANG", help="programming language filter")
    g.add_argument("--min-stars", type=int, dest="min_stars", help="minimum GitHub stars")
    g.add_argument("--max-stars", type=int, dest="max_stars", help="maximum GitHub stars")
    g.add_argument("--repo-type", action="append", dest="types", metavar="TYPE",
                   help="artifact type (docs, issues, prs, readme), repeatable")
    g.add_argument("--repo-source", action="append", dest="sources", metavar="SRC", help="index source, repeatable")
    g.add_argument("--skill", action="append", dest="skills", metavar="SKILL", help="skill/tag filter, repeatable")
    g.add_argument("--topic", help="repository topic")
    g.add_argument("--license", help="repository license")
    g.add_argument("--archived", action="store_true", help="include archived repositories")
    g.add_argument("--fork", action="store_true", help="include forks")

    g = s.add_argument_group("law (with -t law; firecrawl government index, exa legal library)")
    g.add_argument("--jurisdiction", metavar="US-CA", help="jurisdiction code")
    g.add_argument("--court", metavar="NAME", help="court name")

    g = s.add_argument_group("papers")
    g.add_argument("--papers-index", action="store_true", dest="papers_index",
                   help="use firecrawl's free Research Index instead of web pages")
    g.add_argument("--author", action="append", dest="authors", metavar="NAME", help="author filter, repeatable")
    g.add_argument("--category", action="append", dest="categories", metavar="CAT", help="category filter, repeatable")
    g.add_argument("--papers-sort", dest="papers_sort", choices=["relevance", "date_desc"], help="paper sort order")
    g.add_argument("--sort", choices=["relevance", "date_desc"], help="paper sort order (context scholar)")

    g = s.add_argument_group("people and company filters (context)")
    g.add_argument("--explicit", action="store_true", help="people: use the explicit filter mode")
    g.add_argument("--title", action="append", dest="titles", metavar="T", help="job title filter, repeatable")
    g.add_argument("--seniority", action="append", dest="seniorities", metavar="S", help="seniority filter, repeatable")
    g.add_argument("--function", action="append", dest="functions", metavar="F", help="job function filter, repeatable")
    g.add_argument("--region", action="append", dest="regions", metavar="R", help="region filter, repeatable")
    g.add_argument("--city-filter", action="append", dest="cities", metavar="C", help="city filter, repeatable")
    g.add_argument("--company-domain", action="append", dest="company_domains", metavar="D",
                   help="current employer domain, repeatable")
    g.add_argument("--exclude-company-domain", action="append", dest="excluded_company_domains", metavar="D",
                   help="exclude people at these employers, repeatable")
    g.add_argument("--countries", action="append", metavar="CC", help="country filter, repeatable")
    g.add_argument("--years-min", type=int, dest="years_min", help="minimum years of experience")
    g.add_argument("--years-max", type=int, dest="years_max", help="maximum years of experience")
    g.add_argument("--employees-min", type=int, dest="employees_min", help="company: minimum headcount")
    g.add_argument("--employees-max", type=int, dest="employees_max", help="company: maximum headcount")

    g = s.add_argument_group("enterprise (extra credits)")
    g.add_argument("--zdr", action="store_true", help="firecrawl zero data retention (10 credits per search)")
    g.add_argument("--anon", action="store_true", help="firecrawl anonymous enterprise tier")
    s.set_defaults(fn=cmd_search)

    f = sub.add_parser("fetch", parents=[common], help="read URL(s) as clean markdown (JS, bot walls, PDFs/Office docs)")
    f.add_argument("urls", nargs="+")
    f.add_argument("-q", "--question", help="return passages/answer relevant to this question instead of the whole page")
    f.add_argument("--fresh", action="store_true", help="bypass provider caches (live fetch)")
    f.add_argument("--full-page", action="store_true", help="keep nav/header/footer (default: main content only)")
    f.add_argument("--wait", type=int, help="extra ms to wait for JS rendering (context/firecrawl)")
    f.add_argument("--stealth", action="store_true", help="firecrawl enhanced proxy for hard anti-bot sites")
    f.add_argument("--max-chars", type=int, default=30000, help="print at most N chars per page (0 = no limit)")
    f.add_argument("--save", metavar="DIR", help="write each full page to DIR/<slug>.md and print a preview")
    f.add_argument("--advanced", action="store_true",
                   help="parallel Extract advanced mode: clicks and paginates the page toward --question; "
                        "parallel only (no fallback) and costs $5 per 1,000 URLs, can take minutes")

    g = f.add_argument_group("retrieval and output")
    g.add_argument("--as-of", dest="as_of", help="read the page as it stood at this date (exa, parallel)")
    g.add_argument("--max-age-hours", type=int, dest="max_age_hours",
                   help="accept a cached copy no older than N hours (0 = live)")
    g.add_argument("--stored-only", action="store_true", dest="offline",
                   help="keenable: serve the indexed copy only, never a live fetch")
    g.add_argument("--format", choices=["markdown", "html", "json"], dest="fmt", help="tinyfish output format")
    g.add_argument("--partial", action="store_true", help="context: return what loaded when the page times out")
    g.add_argument("--per-url-timeout-ms", type=int, dest="per_url_timeout_ms",
                   help="tinyfish: per-URL timeout in milliseconds")
    g.add_argument("--if-modified", dest="if_modified", metavar="ETAG",
                   help="tinyfish: conditional request with this ETag")
    g.add_argument("--validators", action="store_true", help="tinyfish: also return the page ETag/Last-Modified")
    g.add_argument("--answer-only", action="store_true", dest="answer_only",
                   help="firecrawl: -q returns a written answer, not passages (5 credits per page)")
    g.add_argument("--session-id", dest="session_id", help="keenable session id")

    g = f.add_argument_group("content selection")
    g.add_argument("--select", action="append", dest="include_selectors", metavar="CSS",
                   help="keep only these CSS selectors, repeatable")
    g.add_argument("--drop", action="append", dest="exclude_selectors", metavar="CSS",
                   help="remove these CSS selectors, repeatable")
    g.add_argument("--links", action="store_true", help="tinyfish: include page links")
    g.add_argument("--images", action="store_true", help="tinyfish: include image links")
    g.add_argument("--iframes", action="store_true", help="tinyfish: include iframe links")
    g.add_argument("--metadata", action="store_true", help="tinyfish: include page metadata")
    g.add_argument("--page-markers", action="store_true", dest="page_markers", help="context: numbered PDF pages")
    g.add_argument("--snippets", type=int, metavar="N", help="tinyfish -q: maximum highlight snippets")
    g.add_argument("--max-highlight-chars", type=int, dest="max_highlight_chars",
                   help="tinyfish -q: maximum chars per highlight")

    g = f.add_argument_group("rendering, network and privacy")
    g.add_argument("--country", help="country code for localized rendering (context)")
    g.add_argument("--ocr", action="store_true", help="context: OCR scanned pages (+1 credit per page)")
    g.add_argument("--network", action="store_true", help="context: capture XHR calls (needs --network-url)")
    g.add_argument("--network-url", action="append", dest="network_urls", metavar="URL",
                   help="context: URL to capture when --network is set, repeatable")
    g.add_argument("--proxy", metavar="VALUE",
                   help="context: HOST:PORT (user:pass@ optional); firecrawl: basic|enhanced|auto; "
                        "tinyfish: 2-letter country code (agent; fetch refuses anything else)")
    g.add_argument("--profile", metavar="NAME", help="context: saved browser profile")
    g.add_argument("--dismiss-popups", action="store_true", dest="dismiss_popups",
                   help="context: dismiss cookie and popup overlays")
    g.add_argument("--scroll", type=int, metavar="N", help="context: scroll to load lazy content (1-50)")
    g.add_argument("--frames", dest="include_frames", action="store_true", default=None,
                   help="context: include iframes")
    g.add_argument("--no-frames", dest="include_frames", action="store_false",
                   help="context: skip iframes")
    g.add_argument("--zdr", action="store_true", help="firecrawl: zero data retention (+1 credit)")
    g.add_argument("--lockdown", action="store_true", help="firecrawl: cache-only mode (5 credits on a cache hit)")
    g.add_argument("--redact-pii", action="store_true", dest="redact_pii",
                   help="firecrawl: redact personal data (+4 credits)")
    f.set_defaults(fn=cmd_fetch)

    fd = sub.add_parser("find", parents=[common],
                        help="vertical lookup: places, shopping, flights, hotels, rich results or a price comparison")
    fd.add_argument("kind", choices=["places", "shopping", "flights", "hotels", "rich", "price"])
    fd.add_argument("query", nargs="+", metavar="TARGET", action=_FindTargetAction,
                    help="query words, or the pricing-page URL for price")
    fd.add_argument("-n", "--num", type=int, default=8)
    fd.add_argument("--country", help="2-letter country code")
    fd.add_argument("--fast", action="store_true", help="places: fast mode")
    fd.add_argument("--deep", action="store_true", help="places: advanced mode")

    g = fd.add_argument_group("price (context.dev price.context.dev)")
    g.add_argument("--countries", type=_countries_arg, metavar="CC,CC", help="price: comma-separated 2-letter "
                   "country codes, lowercased (e.g. us,gb,in); default is the service's 14 countries, and more "
                   "than 14 needs CONTEXT_DEV_API_KEY")
    g.add_argument("--fresh", action="store_true",
                   help="price: bypass the cache (X-No-Cache; needs CONTEXT_DEV_API_KEY)")

    g = fd.add_argument_group("places")
    g.add_argument("--near", metavar="PLACE", help="location name or address")
    g.add_argument("--lat", type=float, help="latitude")
    g.add_argument("--lon", type=float, help="longitude")
    g.add_argument("--mode", choices=["fast", "advanced"], help="parallel places mode")
    g.add_argument("--describe", action="store_true", help="brave: add POI details and descriptions")
    g.add_argument("--suggest", action="store_true", help="brave: place autocomplete instead of place search")
    g.add_argument("--open-now", action="store_true", dest="open_now", help="only places open now")
    g.add_argument("--units", choices=["metric", "imperial"], help="brave: distance units")
    g.add_argument("--max-distance", type=float, dest="max_distance", metavar="KM",
                   help="parallel: maximum distance in km")

    g = fd.add_argument_group("shopping")
    g.add_argument("--min-price", type=float, dest="min_price", help="minimum price")
    g.add_argument("--max-price", type=float, dest="max_price", help="maximum price")
    g.add_argument("--condition", choices=["new", "used", "refurbished", "any"], help="item condition")
    g.add_argument("--market", help="parallel shopping market (country code)")
    g.add_argument("--session-id", dest="session_id", help="parallel shopping session id")

    g = fd.add_argument_group("flights")
    g.add_argument("--from", action="append", dest="origin", metavar="IATA", help="origin airport code, repeatable")
    g.add_argument("--to", action="append", dest="destination", metavar="IATA",
                   help="destination airport code, repeatable")
    g.add_argument("--depart", help="departure date YYYY-MM-DD")
    g.add_argument("--return", dest="return_date", help="return date YYYY-MM-DD")
    g.add_argument("--passengers", type=int, help="adult passengers (1-9)")
    g.add_argument("--cabin", choices=["economy", "premium_economy", "business", "first"], help="cabin class")
    g.add_argument("--max-stops", type=int, dest="max_stops", help="maximum stops (0-2)")

    g = fd.add_argument_group("hotels")
    g.add_argument("--place", metavar="PLACE", help="hotel location")
    g.add_argument("--checkin", help="check-in date YYYY-MM-DD")
    g.add_argument("--checkout", help="check-out date YYYY-MM-DD")
    g.add_argument("--guests", type=int, help="number of adults")
    g.add_argument("--rooms", type=int, help="number of rooms")
    g.add_argument("--children-ages", action="append", type=int, dest="children_ages", metavar="AGE",
                   help="child age, repeatable")
    g.add_argument("--property-type", choices=["hotel", "vacation_rental"], dest="property_type",
                   help="hotel or vacation rental")
    g.add_argument("--min-rating", type=float, dest="min_rating", help="minimum guest rating")
    g.add_argument("--hotel-class", action="append", dest="hotel_class", metavar="N",
                   help="star class, repeatable")

    g = fd.add_argument_group("flights and hotels")
    g.add_argument("--currency", metavar="USD", help="price currency")
    g.add_argument("--sort", help="flights best|price|duration|...; hotels relevance|price|rating")
    g.add_argument("--airline", action="append", dest="airlines", metavar="CODE",
                   help="flights: airline code, repeatable")
    g.add_argument("--free-cancellation", action="store_true", dest="free_cancellation",
                   help="hotels: free cancellation only")
    fd.set_defaults(fn=cmd_find)

    sm = sub.add_parser("similar", parents=[common],
                        help="pages similar to a URL (exa; /findSimilar is deprecated, served via contents + search)")
    sm.add_argument("url")
    sm.add_argument("-n", "--num", type=int, default=10)
    sm.add_argument("--include")
    sm.add_argument("--exclude")
    sm.add_argument("--since")
    sm.set_defaults(fn=cmd_similar)

    an = sub.add_parser("answer", parents=[common], help="synthesized answer with citations")
    an.add_argument("question", nargs="+")
    an.add_argument("--deep", action="store_true",
                    help="exa-pro / context ultra / parallel medium / brave high search context / tavily advanced")
    an.add_argument("--schema", help="JSON Schema for a structured answer (inline JSON or @file.json)")
    an.set_defaults(fn=cmd_answer)

    m = sub.add_parser("map", parents=[common], help="list a site's URLs")
    m.add_argument("url")
    m.add_argument("--search", help="rank/filter URLs by this topic")
    m.add_argument("--limit", type=int, default=200)
    m.add_argument("--subdomains", action="store_true", help="include subdomains")
    m.set_defaults(fn=cmd_map)

    c = sub.add_parser("crawl", parents=[common], help="crawl a site/section and return pages as markdown")
    c.add_argument("url")
    c.add_argument("--limit", type=int, default=25, help="max pages (default 25)")
    c.add_argument("--include-paths", help="comma list of path regexes to keep, e.g. 'docs/.*,guide/.*'")
    c.add_argument("--exclude-paths", help="comma list of path regexes to skip")
    c.add_argument("--depth", type=int, help="max link depth from the start URL")
    c.add_argument("--save", metavar="DIR", help="write pages to DIR instead of printing them")
    c.add_argument("--max-chars", type=int, default=4000, help="chars printed per page (0 = all)")
    c.add_argument("--max-wait", type=float, default=300, help="seconds to wait for async crawls")
    c.set_defaults(fn=cmd_crawl)

    g = sub.add_parser("agent", parents=[common], help="browser agent for interactive multi-step tasks on a site")
    g.add_argument("url")
    g.add_argument("goal")
    g.add_argument("--schema", help="JSON Schema the result should follow")
    g.add_argument("--stealth", action="store_true", help="tinyfish stealth browser for bot-protected sites")
    g.add_argument("--proxy", metavar="CC", help="route through a proxy in this country (e.g. US)")
    g.add_argument("--max-wait", type=float, default=480, help="seconds to wait before returning a job handle")

    ac = g.add_argument_group("agent controls (tinyfish; firecrawl ignores some)")
    ac.add_argument("--max-steps", type=int, dest="max_steps", help="maximum agent steps (1-500)")
    ac.add_argument("--max-duration", type=int, dest="max_duration", metavar="SECS",
                    help="maximum run duration in seconds")
    ac.add_argument("--strict", action="store_true", help="tinyfish strict mode: no improvising past the goal")
    ac.add_argument("--profile", metavar="ID", help="tinyfish: run with this saved browser profile")
    ac.add_argument("--use-profile", action="store_true", dest="use_profile",
                    help="tinyfish: reuse the account's default browser profile")
    ac.add_argument("--vault", action="store_true", help="tinyfish: allow credential vault access")
    ac.add_argument("--credential", action="append", dest="credential", metavar="NAME",
                    help="tinyfish: vault credential to expose, repeatable")
    g.set_defaults(fn=cmd_agent)

    it = sub.add_parser("interact", parents=[common],
                        help="run one browser-agent prompt on a loaded page (firecrawl; billed per minute)")
    it.add_argument("url")
    it.add_argument("goal")
    it.add_argument("--profile", metavar="NAME", help="browser profile to use and save")
    it.add_argument("--zdr", action="store_true", help="zero data retention (+2 credits per minute)")
    it.add_argument("--max-wait", type=float, default=480, help="seconds to wait before returning a job handle")
    it.set_defaults(fn=cmd_interact)

    r = sub.add_parser("research", parents=[common], help="long-running multi-source research / list building")
    r.add_argument("query", nargs="+")
    r.add_argument("--effort", default="auto",
                   choices=["auto", "minimal", "low", "medium", "high", "xhigh", "ultra", "max"],
                   help="auto picks a cheap tier (exa auto is metered only with --budget, otherwise fixed low; "
                        "tinyfish research needs an explicit --effort high|max or --budget); ultra/max run "
                        "real-money jobs and need --yes")
    r.add_argument("--schema", help="JSON Schema for structured output (inline JSON or @file.json)")
    r.add_argument("--max-wait", type=float, default=480, help="seconds to wait before returning a job handle")
    r.add_argument("--yes", action="store_true",
                   help="proceed with an ultra/max run after printing the estimated cost")

    g = r.add_argument_group("budget and continuation")
    g.add_argument("--budget", type=float, dest="budget_usd", metavar="USD",
                   help="hard cost cap in USD (exa ultra; $1-$100)")
    g.add_argument("--continue", dest="continue_id", metavar="ID",
                   help="follow up on an earlier run (run or interaction id)")
    g.add_argument("--max-duration", type=int, dest="max_duration", metavar="SECS",
                   help="exa ultra: maximum run duration")
    g.add_argument("--session", dest="session_id", metavar="ID", help="tinyfish: session id")

    g = r.add_argument_group("sources and output")
    g.add_argument("--include", help="only these domains (comma list)")
    g.add_argument("--exclude", help="drop these domains (comma list)")
    g.add_argument("--domain-mode", choices=["include", "exclusive"], dest="domain_mode",
                   help="tinyfish: --include lists allowed domains, exclusive lists blocked ones")
    g.add_argument("--output-language", dest="output_language", metavar="LANG", help="report language")
    g.add_argument("--output-length", choices=["short", "standard", "long"], dest="output_length",
                   help="tavily: report length")
    r.set_defaults(fn=cmd_research)

    j = sub.add_parser("job", parents=[common], help="check/finish/cancel a research, agent or crawl job by handle")
    j.add_argument("handle", help="e.g. exa-research:<id>, parallel-research:<id>, tavily-research:<id>, "
                                  "tinyfish-research:<id>, firecrawl-crawl:<id>")
    j.add_argument("--max-wait", type=float, default=300)
    j.add_argument("--save", metavar="DIR")
    j.add_argument("--max-chars", type=int, default=4000)
    j.add_argument("--cancel", action="store_true", help="cancel the job instead of finishing it")
    j.set_defaults(fn=cmd_job)

    st = sub.add_parser("status", help="keys, paused providers, provider order")
    st.add_argument("--usage", action="store_true", help="also print live account figures (balance, credits, limits)")
    st.set_defaults(fn=cmd_status)

    rs = sub.add_parser("reset", help="un-pause providers that were marked out of credits")
    rs.add_argument("provider_name", nargs="?", default="all", help="provider (or 'all')")
    rs.set_defaults(fn=cmd_reset)

    t = sub.add_parser("test", help="live probe: one tiny search per provider")
    t.add_argument("providers", nargs="*")
    t.set_defaults(fn=cmd_test)
    return ap



def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        a.fn(a)
    except DryRun:
        sys.exit(0)
    except KeyboardInterrupt:
        die("interrupted", 130)