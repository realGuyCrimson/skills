"""wintel.cmd_data: `wi scholar`, `wi decide`, `wi connector` (scholarly, decision and connector data)."""
from __future__ import annotations

from wscore.core import *  # noqa: F401,F403

from .common import deferred_common, deliver, header, run_op
from .output import confirm_cost, info, read_rows, write_output  # noqa: F401
from .registry import OPS  # noqa: F401

# Free Parallel Data Connectors (never billed) and a few Firecrawl Alexandria tools named by the provider reports.
FREE_CONNECTORS = [
    ("pubmed", "PubMed biomedical literature"),
    ("clinicaltrials", "ClinicalTrials.gov trials"),
    ("chembl", "ChEMBL compounds and bioactivity"),
    ("biorxiv", "bioRxiv preprints"),
    ("npi", "NPI registry (US healthcare providers)"),
    ("cms", "CMS coverage (US Medicare)"),
]
ALEXANDRIA_EXAMPLES = ("pubmed", "clinicaltrials", "sec-gov")
# Parallel Task processor prices (USD per run), mirrored from wintel.i_parallel.TASK_PRICE for the cost guard only.
PROCESSOR_PRICES = {"lite": 0.005, "base": 0.01, "core": 0.025, "core2x": 0.05, "pro": 0.10,
                    "ultra": 0.30, "ultra2x": 0.60, "ultra4x": 1.20, "ultra8x": 2.40}


def _authors(v) -> list:
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return [str(x) for x in v or [] if x]


def _paper_text(i: int, r: dict) -> str:
    lines = [f"{i}. {collapse(r.get('title') or '') or '(untitled)'}"]
    meta = []
    authors = _authors(r.get("authors"))
    if authors:
        more = f" and {len(authors) - 6} more" if len(authors) > 6 else ""
        meta.append(", ".join(authors[:6]) + more)
    if r.get("year"):
        meta.append(str(r["year"]))
    if r.get("venue"):
        meta.append(str(r["venue"]))
    if r.get("citations") is not None:
        meta.append(f"{r['citations']} citations")
    if meta:
        lines.append("   " + " | ".join(meta))
    for key, label in (("url", "url"), ("pdf_url", "pdf"), ("doi", "doi")):
        if r.get(key):
            lines.append(f"   {label}: {r[key]}")
    snippet = collapse(r.get("snippet") or r.get("abstract") or "")
    if snippet:
        lines.append("   " + snippet[:400])
    return "\n".join(lines)


def _print_papers(rows: list) -> None:
    rows = [r for r in rows or [] if isinstance(r, dict)]
    if not rows:
        info("# no papers")
        return
    print("\n\n".join(_paper_text(i, r) for i, r in enumerate(rows, 1)))


def _pct(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{f * 100:.1f}%" if 0.0 <= f <= 1.0 else f"{f:.1f}"


def _prob_lines(probs, indent: str = "  ") -> list:
    if not isinstance(probs, dict):
        return []
    out = []
    if all(not isinstance(v, dict) for v in probs.values()):
        for k, v in probs.items():
            out.append(f"{indent}{k}: {_pct(v)}")
    else:
        for k, v in probs.items():
            out.append(f"{indent}{k}:")
            out.extend(_prob_lines(v, indent + "  "))
    return out


def _show(v) -> str:
    if v is None:
        return "(no decision)"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return str(v)


def _decide_text(d: dict) -> str:
    lines = []
    dec = d.get("decision")
    if isinstance(dec, dict):
        lines.append("decision:")
        lines += [f"  {k}: {_show(v)}" for k, v in dec.items()]
    else:
        lines.append(f"decision: {_show(dec)}")
    probs = _prob_lines(d.get("probabilities"))
    if probs:
        lines.append("probabilities:")
        lines += probs
    if d.get("confidence") is not None:
        lines.append(f"confidence: {_pct(d['confidence'])}")
    if d.get("reasoning"):
        lines.append("reasoning:")
        lines.append(str(d["reasoning"]))
    if d.get("structured") is not None:
        lines.append("structured:")
        lines.append(json.dumps(d["structured"], ensure_ascii=False, indent=1, default=str))
    cites = [c for c in d.get("citations") or [] if isinstance(c, dict)]
    if cites:
        lines.append("citations:")
        for i, c in enumerate(cites, 1):
            title, url = c.get("title") or "(no title)", c.get("url") or ""
            lines.append(f"  {i}. {title}" + (f" - {url}" if url else ""))
    return "\n".join(lines)


def _read_text(d: dict) -> str:
    lines = []
    if d.get("title"):
        lines.append(str(d["title"]))
    meta = []
    authors = _authors(d.get("authors"))
    if authors:
        meta.append(", ".join(authors[:6]) + (f" and {len(authors) - 6} more" if len(authors) > 6 else ""))
    if d.get("year"):
        meta.append(str(d["year"]))
    if d.get("doi"):
        meta.append(f"doi: {d['doi']}")
    if d.get("url"):
        meta.append(str(d["url"]))
    if meta:
        lines.append(" | ".join(meta))
    content = str(d.get("content") or "")
    if content:
        lines.append("")
        lines.append(content)
    passages = [str(x) for x in d.get("passages") or [] if str(x).strip()]
    if passages and "\n\n".join(passages).strip() != content.strip():
        lines.append("")
        lines.append("passages:")
        lines += [f"[{i}] {x}" for i, x in enumerate(passages, 1)]
    return "\n".join(lines)


def cmd_scholar_search(a):
    if not str(getattr(a, "query", "") or "").strip():
        die("scholar search needs a query")
    if str(getattr(a, "categories", "") or "").strip():
        NOTES.append("categories are only sent to the firecrawl research index; exa/context have no category filter")
    p, data, attempts, secs = run_op("scholar", a, lambda p, fn: fn(a))
    mode = str(data.get("mode") or "") if isinstance(data, dict) else ""
    if getattr(a, "json", False):
        deliver("scholar", a, p, data, attempts, secs)
        return
    header("scholar", p, secs, attempts, mode)
    rows = (data.get("results") or []) if isinstance(data, dict) else data
    if getattr(a, "out", None):
        write_output(rows, a.out)
    else:
        _print_papers(rows)


def cmd_scholar_read(a):
    ident = str(getattr(a, "identifier", "") or "").strip()
    if not ident:
        die("scholar read needs a DOI, arXiv id, PMID or paper URL")
    mode = (getattr(a, "mode", None) or "").strip().lower()
    if mode in ("similar", "citers", "references") and not (getattr(a, "intent", None)
                                                            or getattr(a, "query", None)):
        die(f"--mode {mode} needs --intent (what to rank the related papers for)")
    p, data, attempts, secs = run_op("scholar_read", a, lambda p, fn: fn(ident, a))
    mode = str(data.get("mode") or "") if isinstance(data, dict) else ""
    if getattr(a, "json", False):
        deliver("scholar_read", a, p, data, attempts, secs)
        return
    header("scholar_read", p, secs, attempts, mode)
    if getattr(a, "out", None):
        write_output(data, a.out)
    elif isinstance(data, dict) and data.get("results"):
        if data.get("title"):
            print(str(data["title"]))
        _print_papers(data["results"])
    elif isinstance(data, dict):
        print(_read_text(data))
    else:
        print(data)


def cmd_decide(a):
    question = str(getattr(a, "question", "") or "").strip()
    if not question:
        die("decide needs a question")
    options = getattr(a, "options", None)
    if isinstance(options, str):
        options = [x.strip() for x in options.split(",") if x.strip()]
    if options and len(options) < 2:
        die("--options needs at least two comma-separated choices")
    a.options = options or None
    a.schema = load_json_arg(getattr(a, "schema", None), "schema")
    p, data, attempts, secs = run_op("decide", a, lambda p, fn: fn(a))
    mode = str(data.get("mode") or "") if isinstance(data, dict) else ""
    if getattr(a, "json", False):
        deliver("decide", a, p, data, attempts, secs)
        return
    header("decide", p, secs, attempts, mode)
    if getattr(a, "out", None):
        write_output(data, a.out)
    elif isinstance(data, dict):
        print(_decide_text(data))
    else:
        print(_show(data))


def _coerce(v: str):
    low = v.lower()
    if low in ("true", "false"):
        return low == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def _print_connectors() -> None:
    print("free connectors (parallel):")
    for name, desc in FREE_CONNECTORS:
        print(f"  {name:<15} {desc}")
    print("  carbonarc       pay per use; add --paid")
    print("alexandria (firecrawl; opt-in with --alexandria, tools discovered at runtime), e.g.:")
    print("  " + ", ".join(ALEXANDRIA_EXAMPLES))


def cmd_connector(a):
    if getattr(a, "list_sources", False):
        _print_connectors()
        return
    source = str(getattr(a, "source", "") or "").strip()
    if not source:
        die("connector needs a source (pubmed, clinicaltrials, chembl, biorxiv, npi, cms, or an Alexandria tool); "
            "--list shows them")
    params = {}
    for kv in getattr(a, "param", None) or []:
        key, sep, val = str(kv).partition("=")
        if not sep or not key.strip():
            die(f"--param {kv!r}: expected key=value (e.g. --param limit=25)")
        params[key.strip()] = _coerce(val.strip())
    if getattr(a, "paid", False):
        params["paid"] = True
    a.params = params
    a.alexandria = bool(getattr(a, "alexandria", False))
    if a.alexandria and not getattr(a, "provider", None):
        a.provider = "firecrawl"  # --alexandria names Firecrawl's tool, so try Firecrawl first (and only, with --only)
    if not str(getattr(a, "query", "") or "").strip():
        die("connector needs a query")
    proc = str(params.get("processor") or "").strip().lower()
    if proc in PROCESSOR_PRICES:
        confirm_cost(PROCESSOR_PRICES[proc], a, f"connector {source} on parallel processor {proc}")
    p, data, attempts, secs = run_op("connector", a, lambda p, fn: fn(a))
    mode = str(data.get("mode") or "") if isinstance(data, dict) else ""
    if getattr(a, "json", False):
        deliver("connector", a, p, data, attempts, secs)
        return
    header("connector", p, secs, attempts, mode)
    rows = (data.get("results") or []) if isinstance(data, dict) else data
    write_output(rows, getattr(a, "out", None))


def register(sub, common):
    """Add this group's subparsers to `sub` (each with parents=[common] and set_defaults(fn=...))."""
    sch = sub.add_parser("scholar", parents=[common],
                         help="scholarly literature: search papers or read one paper")
    ssub = sch.add_subparsers(dest="scholar_cmd", required=True, metavar="search|read")
    deferred = deferred_common(common)

    s = ssub.add_parser("search", parents=[deferred], help="search papers by topic")
    s.add_argument("query")
    s.add_argument("-n", "--num", type=int, help="number of papers")
    s.add_argument("--since", help="published on/after (YYYY-MM-DD, YYYY or 7d)")
    s.add_argument("--until", help="published on/before (YYYY-MM-DD, YYYY or 7d)")
    s.add_argument("--authors", help="author names, comma-separated")
    s.add_argument("--categories", help="subject categories, comma-separated (Firecrawl index)")
    s.add_argument("--sort", choices=["relevance", "date_desc"], help="result order")
    s.set_defaults(fn=cmd_scholar_search)

    r = ssub.add_parser("read", parents=[deferred], help="read one paper, or its related papers")
    r.add_argument("identifier", help="DOI, arXiv id, PMID or paper URL")
    r.add_argument("--query", help="what to pull passages for; also the ranking intent")
    r.add_argument("-n", "--num", type=int, help="passages or related papers to return")
    r.add_argument("--mode", choices=["similar", "citers", "references"], help="return related papers")
    r.add_argument("--intent", help="what the related papers are ranked for")
    r.add_argument("--anchor", action="append", dest="anchors", metavar="ID",
                   help="extra paper id to rank against (repeatable)")
    r.set_defaults(fn=cmd_scholar_read)

    d = sub.add_parser("decide", parents=[common], help="typed decision with probabilities")
    d.add_argument("question")
    d.add_argument("--options", help="comma-separated choices (at least two)")
    d.add_argument("--schema", help="decision JSON Schema (inline JSON or @file.json)")
    d.add_argument("--prompt", help="extra decision instructions")
    d.add_argument("-n", "--num", type=int, help="search results to base the decision on (Exa)")
    d.set_defaults(fn=cmd_decide)

    c = sub.add_parser("connector", parents=[common],
                       help="free data connectors: pubmed, clinicaltrials, chembl, biorxiv, npi, cms")
    c.add_argument("source", nargs="?", help="connector name, or provider/capability for Alexandria")
    c.add_argument("query", nargs="?", help="what to retrieve from the source")
    c.add_argument("--list", action="store_true", dest="list_sources", help="list the free connectors and exit")
    c.add_argument("--param", action="append", metavar="K=V", help="connector option (repeatable), e.g. limit=25")
    c.add_argument("--alexandria", action="store_true", help="use Firecrawl Alexandria tools (opt-in, per-record)")
    c.add_argument("--paid", action="store_true", help="allow pay-per-use connectors (e.g. carbonarc)")
    c.add_argument("-n", "--num", type=int, help="results to return")
    c.set_defaults(fn=cmd_connector)
