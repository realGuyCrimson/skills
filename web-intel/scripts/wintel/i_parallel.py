"""wintel.i_parallel: Parallel adapters for the professional `wi` commands (decisions, leads, enrichment, connectors, entity search).

CAPS maps a pro op name to its adapter; wintel/registry.py builds the tables. See reference/ARCHITECTURE.md.

Endpoints used:
  POST /v1/decisions                                     typed probability / choice / score answers (A11)
  POST /v1beta/findall/runs                              FindAll leads (B3: exclude_list)
  POST /v1beta/findall/runs/{id}/enrich                  FindAll enrichments (per-match Task API fields)
  POST /v1beta/findall/entity-search                     synchronous people/company search
  POST /v1/tasks/runs                                    Task API: enrich, company/people enrich, connectors
  POST /v1/tasks/groups + /runs + GET {id}               Task Groups batch enrichment (B10)
"""
from __future__ import annotations

from wscore.core import *  # noqa: F401,F403


FB = "https://api.parallel.ai/v1beta"

# (name, USD per run, approximate field capacity) from the Processors + Pricing pages (2026-12-12).
TASK_PROCESSORS = [
    ("lite", 0.005, 2), ("base", 0.01, 5), ("core", 0.025, 10), ("core2x", 0.05, 10),
    ("pro", 0.10, 20), ("ultra", 0.30, 20), ("ultra2x", 0.60, 25), ("ultra4x", 1.20, 25),
    ("ultra8x", 2.40, 25),
]
TASK_PRICE = {n: p for n, p, _ in TASK_PROCESSORS}
ULTRA = ("ultra", "ultra2x", "ultra4x", "ultra8x")
PRO = "pro"

# generator -> (fixed USD, USD per match); preview has no per-match cost.
FINDALL_GENERATORS = {"preview": (0.10, 0.0), "base": (0.25, 0.03), "core": (2.00, 0.15), "pro": (10.00, 1.00)}

FREE_CONNECTORS = {
    "pubmed": "pubmed", "clinicaltrials": "clinical_trials", "clinical_trials": "clinical_trials",
    "chembl": "chembl", "biorxiv": "biorxiv", "npi": "npi_registry", "npi_registry": "npi_registry",
    "cms": "cms_coverage", "cms_coverage": "cms_coverage",
}
PAID_CONNECTORS = {"carbonarc"}

_STATUS_DONE = ("completed", "failed", "cancelled")
_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")  # ids that may go into a URL path (ARCHITECTURE.md rule 7)


def _path_id(value, label: str) -> str:
    """Validate an id that goes into a URL path, then quote it."""
    s = str(value or "")
    if not _ID_RE.fullmatch(s):
        raise ProviderError("unsupported", f"{label} {value!r} has characters that are unsafe in a URL path")
    return urllib.parse.quote(s, safe="")


def _max_wait(a, default: float) -> float:
    """a.max_wait in seconds; 0 is a real value (check once, then hand back a job handle)."""
    value = getattr(a, "max_wait", None)
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_list(v) -> list:
    if not v:
        return []
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return [str(x).strip() for x in v if str(x).strip()]


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


# --- columns / schemas -------------------------------------------------------------------------------------------

COLUMN_TYPES = ("string", "number", "integer", "boolean", "array", "object")


def _columns(columns) -> list:
    """a.columns: [{"name","description","type"}] (bare strings are accepted as string columns)."""
    if isinstance(columns, str):
        try:
            columns = json.loads(columns)
        except json.JSONDecodeError:
            columns = _as_list(columns)
    out = []
    for c in columns or []:
        if isinstance(c, str) and c.strip():
            out.append({"name": c.strip(), "description": c.strip(), "type": "string"})
        elif isinstance(c, dict) and c.get("name"):
            t = str(c.get("type") or "string").lower()
            out.append({"name": str(c["name"]), "description": str(c.get("description") or c["name"]),
                        "type": t if t in COLUMN_TYPES else "string"})
    return out


def _column_schema(c: dict) -> dict:
    """A complete JSON-Schema fragment: arrays need items and objects need properties, or Parallel may 422."""
    out = {"type": c["type"], "description": c["description"]}
    if c["type"] == "array":
        out["items"] = {"type": "string"}
    elif c["type"] == "object":
        out["properties"] = {}
    return out


def schema_from_columns(columns) -> dict:
    cols = _columns(columns)
    if not cols:
        raise ProviderError("unsupported", "enrich needs columns: [{'name','description','type'}]")
    props = {c["name"]: _column_schema(c) for c in cols}
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


# --- processor choice --------------------------------------------------------------------------------------------

def _explicit_processor(name, a) -> str:
    name = str(name or "").strip().lower()
    if not name:
        return ""
    max_cost = getattr(a, "max_cost", None)
    if max_cost in (None, ""):
        max_cost = None
    if name not in TASK_PRICE:
        NOTES.append(f"parallel: unknown processor {name!r}; choosing by field count")
        return ""
    if name in ULTRA and max_cost is None:
        NOTES.append(f"parallel: {name} is above pro and needs a.max_cost; using pro")
        return PRO
    return name


DEFAULT_ENRICH_CAP = 0.05  # USD: a default (unbudgeted) enrich must stay at or under this per call


def _money(value, label: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ProviderError("unsupported", f"{label} is not a number: {value!r}")


def _pick_processor(nfields: int, rows: int, a, env: str = "WS_PARALLEL_ENRICH_PROCESSOR",
                    want=None) -> str:
    """Cheapest processor that fits the field count, never above a.max_cost (or the 5-cent default cap)."""
    max_cost = _money(getattr(a, "max_cost", None), "a.max_cost")
    explicit = _explicit_processor(want or getattr(a, "processor", None) or cfg(env), a)
    n = max(rows, 1)
    default_cap = max_cost is None and not explicit
    budget = DEFAULT_ENRICH_CAP if default_cap else max_cost
    fits_budget = lambda p: budget is None or TASK_PRICE[p] * n <= budget + 1e-9
    if explicit:
        if fits_budget(explicit):
            return explicit
        NOTES.append(f"parallel: {explicit} exceeds a.max_cost ${budget:.2f} for {n} row(s); stepping down")
    allowed = [t for t in TASK_PROCESSORS if budget is not None or t[0] not in ULTRA]
    fit = [t for t in allowed if t[2] >= nfields]
    if fit:
        for name, _price, _cap in fit:
            if fits_budget(name):
                return name
    else:
        for name, _price, _cap in allowed:
            if fits_budget(name):
                NOTES.append(f"parallel: {nfields} fields over the cheapest processor's guide; using {name}")
                return name
    if default_cap:
        raise ProviderError("unsupported", f"{nfields} field(s) x {n} row(s) need more than the default "
                                           f"${DEFAULT_ENRICH_CAP:.2f} cap; pass a.max_cost or a.processor to allow it")
    raise ProviderError("unsupported", f"a.max_cost ${budget:.2f} cannot cover a single run (cheapest that fits "
                                       f"{nfields} fields is ${(fit[0] if fit else allowed[0])[1]:.3f} x {n} row(s))")


def _cheapest_processor(nfields: int) -> str:
    for name, _price, cap in TASK_PROCESSORS:
        if name not in ULTRA and cap >= nfields:
            return name
    return PRO


def _cost_note(proc: str, rows: int) -> None:
    total = TASK_PRICE.get(proc, 0.0) * max(rows, 1)
    if total >= 0.05:
        NOTES.append(f"parallel: {proc} costs ${TASK_PRICE[proc]:.3f}/run ({max(rows, 1)} row(s), ~${total:.2f})")


# --- Task API ----------------------------------------------------------------------------------------------------

def _check_size(body: dict) -> None:
    size = len(json.dumps(body.get("task_spec") or {})) + len(str(body.get("input") or ""))
    if size > 25000:
        raise ProviderError("unsupported", f"task spec + input is {size:,} chars; Parallel's limit is 25,000")


def _task_result(run_id: str, max_wait: float, a):
    qid = _path_id(run_id, "task run id")
    st = None
    try:
        st = poll(lambda: api("parallel", "GET", f"{PAR}/tasks/runs/{qid}", timeout=60),
                  lambda s: s.get("status") in _STATUS_DONE, max_wait, 10, f"parallel-task:{run_id}")
    except JobPending as e:
        raise ProviderError("timeout", f"task run {run_id} still {e.status} after {max_wait:.0f}s")
    if st.get("status") == "failed":
        err = st.get("error") or {}
        raise ProviderError("http", f"task run {run_id} failed: {err.get('message') or _err_text(json.dumps(err))}")
    if st.get("status") == "cancelled":
        raise ProviderError("http", f"task run {run_id} was cancelled")
    r = api("parallel", "GET", f"{PAR}/tasks/runs/{qid}/result", timeout=getattr(a, "timeout", None) or 90)
    out = r.get("output") or {}
    if out.get("content") in (None, "", [], {}):
        raise ProviderError("empty", f"task run {run_id} completed with no output")
    return out


def _run_task(input_text, schema: dict, proc: str, a, body_extra: dict | None = None) -> dict:
    body = {"input": input_text, "processor": proc,
            "task_spec": {"output_schema": {"type": "json", "json_schema": schema}}}
    body.update(body_extra or {})
    _check_size(body)
    r = api("parallel", "POST", f"{PAR}/tasks/runs", body=body, timeout=getattr(a, "timeout", None) or 60)
    rid = r.get("run_id")
    if not rid:
        raise ProviderError("http", f"could not start task run: {str(r)[:150]}")
    return _task_result(rid, _max_wait(a, 600), a)


def _basis_meta(out: dict, names) -> tuple:
    """FieldBasis -> ({field: confidence}, [citation urls]). Dot paths (key_executives.0) fold into the top field."""
    conf, urls = {}, []
    for b in out.get("basis") or []:
        top = str(b.get("field") or "").split(".")[0]
        if top in names and b.get("confidence"):
            conf.setdefault(top, b["confidence"])
        for c in b.get("citations") or []:
            u = c.get("url")
            if u and u not in urls:
                urls.append(u)
    return conf, urls


def _row_from_output(out: dict, cols: list) -> dict:
    content = out.get("content") if isinstance(out.get("content"), dict) else {}
    row = {c["name"]: content.get(c["name"]) for c in cols}
    conf, urls = _basis_meta(out, {c["name"] for c in cols})
    if conf:
        row["_confidence"] = conf
    if urls:
        row["_sources"] = urls
    return row


# --- decide ------------------------------------------------------------------------------------------------------

def _qname(name) -> str:
    """Parallel question names allow only ASCII letters, numbers, underscores and hyphens."""
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", str(name or "decision")).strip("_")
    return s[:64] or "decision"


def _decision_questions(a) -> dict:
    name = _qname(getattr(a, "name", None))
    options = getattr(a, "options", None)
    schema = getattr(a, "schema", None)
    question = (getattr(a, "question", None) or "").strip()
    if options:
        opts = _as_list(options)
        if len(opts) < 2:
            raise ProviderError("unsupported", "decide needs at least two a.options for a choice question")
        return {name: {"type": "choice", "instructions": question or f"Which option applies to {name}?",
                       "criteria": {o: f"The answer is {o}." for o in opts}}}
    if isinstance(schema, dict) and schema and all(isinstance(v, dict) and v.get("instructions")
                                                  for v in schema.values()):
        return {_qname(k): v for k, v in schema.items()}  # already a questions map
    if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
        out = {}
        for key, prop in schema["properties"].items():
            qkey = _qname(key)
            prop = prop if isinstance(prop, dict) else {}
            desc = prop.get("description") or f"Does {key} hold for this entity?"
            enum = prop.get("enum") or []
            if str(prop.get("type")).lower() == "boolean":
                out[qkey] = {"type": "noul", "instructions": desc}
            elif enum:
                out[qkey] = {"type": "choice", "instructions": desc,
                             "criteria": {str(v): f"{key} is {v}." for v in enum}}
            else:
                out[qkey] = {"type": "noul", "instructions": desc}
        if out:
            return out
    return {name: {"type": "noul", "instructions": question or "Is this statement true?"}}


def _usable_questions_schema(schema) -> bool:
    if not isinstance(schema, dict) or not schema:
        return False
    if isinstance(schema.get("properties"), dict) and schema["properties"]:
        return True
    return all(isinstance(v, dict) and v.get("instructions") for v in schema.values())


def parallel_decide(a):
    """Decisions API (POST /v1/decisions): noul probability, choice, or score with shared citations."""
    question = (getattr(a, "question", None) or "").strip()
    if not question and not getattr(a, "options", None) and not _usable_questions_schema(getattr(a, "schema", None)):
        raise ProviderError("unsupported", "decide needs a.question, a.options or a schema with questions")
    questions = _decision_questions(a)
    state = getattr(a, "state", None)
    if state is None:
        about = getattr(a, "about", None)
        state = {"entity": about} if about else {}
    mode = "fast"  # the API only accepts const "fast"
    asked = (getattr(a, "mode", None) or "fast").strip().lower()
    if asked != "fast":
        NOTES.append(f"parallel: Decisions only supports mode fast (asked for {asked})")
    body = {"state": state, "questions": questions, "mode": mode}
    r = api("parallel", "POST", f"{PAR}/decisions", body=body, timeout=getattr(a, "timeout", None) or 60)
    answers = r.get("answers") or {}
    if not answers:
        raise ProviderError("empty", "no answers returned")
    values, probs = {}, {}
    for qname, ans in answers.items():
        t = ans.get("type")
        if t == "noul":
            values[qname] = ans.get("noul")
        elif t == "choice":
            values[qname] = ans.get("choice")
        elif t == "score":
            values[qname] = ans.get("score")
        else:
            values[qname] = {"type": "refusal"}
            NOTES.append(f"parallel: {qname} was refused (no decision); treat it as a separate outcome")
        if ans.get("probabilities"):
            probs[qname] = ans["probabilities"]
    single = len(values) == 1
    res = {"decision": next(iter(values.values())) if single else values,
           "citations": [{"title": c.get("title") or "", "url": c.get("url") or ""}
                         for c in r.get("citations") or [] if c.get("url")],
           "mode": r.get("mode") or mode}
    if probs:
        res["probabilities"] = next(iter(probs.values())) if single else probs
    return res


# --- leads (FindAll) ---------------------------------------------------------------------------------------------

def _exclude_list(entries) -> list:
    out = []
    for e in _as_list(entries) if isinstance(entries, str) else (entries or []):
        if isinstance(e, dict):
            name, url = str(e.get("name") or ""), str(e.get("url") or "")
        else:
            name = str(e).strip()
            url = f"https://{name}" if "." in name and " " not in name and "/" not in name else ""
        if name or url:
            out.append({"name": name or url, "url": url})
    if len(out) > 10000:
        NOTES.append(f"parallel: exclude_list capped at 10,000 entries ({len(out)} given)")
        out = out[:10000]
    return out


def _match_conditions(a, objective: str) -> list:
    raw = getattr(a, "conditions", None)
    if raw:
        out = []
        for i, c in enumerate(raw if isinstance(raw, list) else [raw]):
            if isinstance(c, dict) and c.get("description"):
                out.append({"name": str(c.get("name") or f"condition_{i}"), "description": str(c["description"])})
            elif str(c).strip():
                out.append({"name": f"condition_{i}", "description": str(c).strip()})
        if out:
            return out
    return [{"name": "matches_objective", "description": objective}]


def _budget(a):
    mc = getattr(a, "max_cost", None)
    if mc not in (None, ""):
        return _money(mc, "a.max_cost")
    env = cfg("WS_PARALLEL_LEADS_BUDGET")
    if env:
        return _money(env, "WS_PARALLEL_LEADS_BUDGET")
    return None


def _leads_plan(num: int, ncols: int, a) -> tuple:
    """Pick generator + match_limit + enrichment processor honouring a.max_cost / WS_PARALLEL_LEADS_BUDGET."""
    budget = _budget(a)
    eproc = _cheapest_processor(ncols) if ncols else None
    eprice = TASK_PRICE[eproc] if eproc else 0.0
    want = (getattr(a, "generator", None) or cfg("WS_PARALLEL_FINDALL_GENERATOR") or "").strip().lower()
    if want not in FINDALL_GENERATORS:
        want = ""

    def limit_for(gen: str) -> int:
        fixed, per = FINDALL_GENERATORS[gen]
        if gen == "preview":
            return max(5, min(num, 10))
        if budget is None:
            return num
        step = per + eprice
        return min(num, int((budget - fixed) / step + 1e-9)) if step > 0 else num

    if want:
        fixed, per = FINDALL_GENERATORS[want]
        if budget is not None and fixed > budget + 1e-9:
            raise ProviderError("unsupported", f"FindAll generator {want} costs ${fixed:.2f} + ${per:.2f}/match, "
                                               f"over a.max_cost ${budget:.2f}; raise the cap or pass a cheaper generator")
        limit = limit_for(want)
        if limit < 5:
            raise ProviderError("unsupported", f"FindAll generator {want} cannot reach 5 matches within a.max_cost "
                                               f"${budget:.2f}; raise the cap")
        est = fixed + (per + eprice) * limit
        if budget is not None and est > budget + 1e-9:
            raise ProviderError("unsupported", f"FindAll {want} + enrichment is ~${est:.2f}, over a.max_cost "
                                               f"${budget:.2f}; raise the cap or drop the columns")
        NOTES.append(f"parallel: FindAll {want}, match_limit {limit}, estimated ${est:.2f}")
        return want, limit, eproc

    if budget is None:
        NOTES.append("parallel: FindAll preview run ($0.10 fixed, 5-10 candidates, not a full list); "
                     "enrichment is skipped without a.max_cost or a.generator")
        return "preview", max(5, min(num, 10)), None

    # a.max_cost is a ceiling: try the cheapest full generator first and only move up when a cheaper one
    # cannot return the requested rows.
    best = None  # (generator, match_limit, estimate)
    for gen in ("base", "core", "pro"):
        fixed, per = FINDALL_GENERATORS[gen]
        if fixed > budget + 1e-9:
            continue
        limit = limit_for(gen)
        if limit < 5:
            continue
        est = fixed + (per + eprice) * limit
        if est > budget + 1e-9:
            continue
        if best is None or limit > best[1] or (limit == best[1] and est < best[2]):
            best = (gen, limit, est)
        if limit >= num:
            NOTES.append(f"parallel: FindAll {gen}, match_limit {limit}, estimated ${est:.2f}")
            return gen, limit, eproc
    if best:
        gen, limit, est = best
        NOTES.append(f"parallel: a.max_cost ${budget:.2f} covers only {limit} of {num} requested rows; "
                     f"FindAll {gen}, estimated ${est:.2f}")
        return gen, limit, eproc
    fixed, _per = FINDALL_GENERATORS["preview"]
    limit = max(5, min(num, 10))
    est = fixed + eprice * limit
    if fixed <= budget + 1e-9 and est <= budget + 1e-9:
        NOTES.append(f"parallel: a.max_cost ${budget:.2f} only covers a FindAll preview run "
                     f"(match_limit {limit}, estimated ${est:.2f})")
        return "preview", limit, eproc
    raise ProviderError("unsupported", f"a.max_cost ${budget:.2f} cannot cover FindAll plus enrichment; "
                                       f"raise the cap or drop the columns")


def _findall_rows(candidates: list, cols: list) -> list:
    rows = []
    for c in candidates:
        out = c.get("output") or {}
        row = {"name": c.get("name") or "", "url": c.get("url") or ""}
        for col in cols:
            if col in ("name", "url"):  # the candidate already supplies these; a column must not blank them
                continue
            v = out.get(col)
            row[col] = v.get("value") if isinstance(v, dict) and "value" in v else v
        urls = []
        for b in c.get("basis") or []:
            for cit in b.get("citations") or []:
                u = cit.get("url")
                if u and u not in urls:
                    urls.append(u)
        if urls:
            row["_sources"] = urls
        rows.append(row)
    return rows


def _findall_wait(fid: str, max_wait: float) -> dict:
    qid = _path_id(fid, "FindAll run id")
    st = poll(lambda: api("parallel", "GET", f"{FB}/findall/runs/{qid}", timeout=60),
              lambda s: not (s.get("status") or {}).get("is_active", True)
              and (s.get("status") or {}).get("status") in _STATUS_DONE,
              max_wait, 10, f"parallel-leads:{fid}")
    status = st.get("status") or {}
    if status.get("status") in ("failed", "cancelled"):
        raise ProviderError("http", f"FindAll run {fid} {status.get('status')}: {status.get('termination_reason') or ''}")
    return api("parallel", "GET", f"{FB}/findall/runs/{qid}/result", timeout=90)


def _leads_result(fid: str, cols, max_wait: float, mode: str, include_unmatched=None) -> dict:
    r = _findall_wait(fid, max_wait)
    cands = r.get("candidates") or []
    if include_unmatched is None:
        include_unmatched = False
    matched = [c for c in cands if include_unmatched or c.get("match_status") == "matched"]
    if not matched:
        raise ProviderError("empty", f"FindAll run {fid} matched 0 candidates")
    if cols is None:
        names = []
        for c in matched:
            for k, v in (c.get("output") or {}).items():
                if isinstance(v, dict) and v.get("type") == "enrichment" and k not in names:
                    names.append(k)
    else:
        names = []
        for c in cols:
            if c["name"] not in names:
                names.append(c["name"])
    return {"rows": _findall_rows(matched, names),
            "columns": ["name", "url"] + [n for n in names if n not in ("name", "url")], "mode": mode}


def parallel_leads(a):
    """FindAll leads (POST /v1beta/findall/runs + /enrich). Async: raises JobPending past a.max_wait."""
    objective = (getattr(a, "query", None) or "").strip()
    if not objective:
        raise ProviderError("unsupported", "leads needs a.query: the ideal-customer description")
    cols = _columns(getattr(a, "columns", None))
    try:
        num = int(getattr(a, "num", None) or 10)
    except (TypeError, ValueError):
        num = 10
    if num < 5:
        NOTES.append(f"parallel: FindAll's minimum match_limit is 5 (asked for {num})")
        num = 5
    num = min(num, 1000)
    gen, limit, eproc = _leads_plan(num, len(cols), a)
    entity_type = (getattr(a, "entity_type", None) or "companies").strip().lower()
    body = {"objective": objective, "entity_type": entity_type,
            "match_conditions": _match_conditions(a, objective), "generator": gen, "match_limit": limit}
    excl = _exclude_list(getattr(a, "exclude", None))
    if excl:
        body["exclude_list"] = excl
    eschema = schema_from_columns(cols) if (cols and eproc) else None  # validate before the billed run starts
    r = api("parallel", "POST", f"{FB}/findall/runs", body=body, timeout=getattr(a, "timeout", None) or 60)
    fid = r.get("findall_id")
    if not fid:
        raise ProviderError("http", f"could not start FindAll run: {str(r)[:150]}")
    qid = _path_id(fid, "FindAll run id")
    if eschema:
        try:
            api("parallel", "POST", f"{FB}/findall/runs/{qid}/enrich",
                body={"processor": eproc, "output_schema": {"type": "json", "json_schema": eschema}},
                timeout=getattr(a, "timeout", None) or 60)
        except ProviderError as e:
            NOTES.append(f"parallel: FindAll run {fid} started but enrichment failed ({e.msg}); "
                         f"finish it with `wi job parallel-leads:{fid}`")
            raise JobPending(f"parallel-leads:{fid}", "enrich-failed")
    return _leads_result(fid, cols if eschema else None, _max_wait(a, 300), f"findall-{gen}",
                         bool(getattr(a, "include_unmatched", False)))


def finish_parallel_leads(fid, max_wait):
    return _leads_result(fid, None, max_wait, "findall")


# --- enrich ------------------------------------------------------------------------------------------------------

def parallel_enrich(row, columns, a):
    """Task API enrichment of one row (POST /v1/tasks/runs), columns -> output JSON schema."""
    if not isinstance(row, dict):
        raise ProviderError("unsupported", "enrich needs one input row as a dict")
    cols = _columns(columns)
    schema = schema_from_columns(cols)
    proc = _pick_processor(len(cols), 1, a)
    _cost_note(proc, 1)
    out = _run_task(json.dumps(row, ensure_ascii=False), schema, proc, a)
    return _row_from_output(out, cols)


def _group_wait(gid: str, max_wait: float) -> None:
    qid = _path_id(gid, "task group id")
    try:
        poll(lambda: api("parallel", "GET", f"{PAR}/tasks/groups/{qid}", timeout=60),
             lambda s: not (s.get("status") or {}).get("is_active", True), max_wait, 10, f"parallel-group:{gid}")
    except JobPending:
        raise ProviderError("timeout", f"task group {gid} still active after {max_wait:.0f}s")


def parallel_enrich_batch(rows, columns, a):
    """Task Groups (B10): create a group, add up to 1,000 rows per POST, read each run's result in order."""
    rows = list(rows or [])
    if not rows:
        return []
    cols = _columns(columns)
    schema = schema_from_columns(cols)
    proc = _pick_processor(len(cols), len(rows), a)
    _cost_note(proc, len(rows))
    spec = {"output_schema": {"type": "json", "json_schema": schema}}
    g = api("parallel", "POST", f"{PAR}/tasks/groups", body={}, timeout=getattr(a, "timeout", None) or 60)
    gid = g.get("taskgroup_id")
    if not gid:
        raise ProviderError("http", f"could not create task group: {str(g)[:150]}")
    gid_path = _path_id(gid, "task group id")
    run_ids = []
    for i in range(0, len(rows), 1000):
        chunk = rows[i:i + 1000]
        body = {"default_task_spec": spec,
                "inputs": [{"input": json.dumps(r, ensure_ascii=False), "processor": proc} for r in chunk]}
        rr = api("parallel", "POST", f"{PAR}/tasks/groups/{gid_path}/runs", body=body,
                 timeout=getattr(a, "timeout", None) or 60)
        ids = rr.get("run_ids") or []
        if len(ids) != len(chunk):
            raise ProviderError("http", f"group {gid} accepted {len(ids)} of {len(chunk)} runs")
        run_ids.extend(ids)
    _group_wait(gid, _max_wait(a, 1200))
    out = []
    for rid in run_ids:
        try:
            rid_path = _path_id(rid, "task run id")
            st = api("parallel", "GET", f"{PAR}/tasks/runs/{rid_path}", timeout=60)
            if st.get("status") != "completed":
                out.append({"_error": f"run {rid} {st.get('status')}"})
                continue
            res = api("parallel", "GET", f"{PAR}/tasks/runs/{rid_path}/result",
                      timeout=getattr(a, "timeout", None) or 90)
            out.append(_row_from_output(res.get("output") or {}, cols))
        except ProviderError as e:
            out.append({"_error": f"run {rid}: {e.msg}"})
    return out


# --- connectors (Data Connectors) ----------------------------------------------------------------

def _schema_for_query(a) -> dict:
    schema = getattr(a, "schema", None)
    if isinstance(schema, dict):
        if schema.get("type") == "array":
            return {"type": "object", "properties": {"items": schema},
                    "required": ["items"], "additionalProperties": False}
        if schema.get("type") == "object" and schema.get("properties"):
            return schema
        NOTES.append("parallel: a.schema root must be an object; answers come back as text")
    return {"type": "object",
            "properties": {"answer": {"type": "string", "description": "Findings for the query, with sources named."}},
            "required": ["answer"], "additionalProperties": False}


def parallel_connector(a):
    """Data Connectors (A14) inside a Task run: free pubmed/clinical_trials/chembl/biorxiv/npi/cms; paid gated."""
    query = (getattr(a, "query", None) or "").strip()
    if not query:
        raise ProviderError("unsupported", "connector needs a.query")
    params = getattr(a, "params", None) or {}
    paid = bool(params.get("paid"))
    sources = _as_list(getattr(a, "source", None))
    free, pay = [], []
    for s in sources:
        key = s.lower()
        if key in FREE_CONNECTORS and FREE_CONNECTORS[key] not in free:
            free.append(FREE_CONNECTORS[key])
        elif key in PAID_CONNECTORS:
            if paid:
                pay.append(key)
            else:
                NOTES.append(f"parallel: {key} is pay-per-use and was skipped; set params paid=true to use it")
        else:
            NOTES.append(f"parallel: unknown connector {s!r} skipped")
    if not free and not pay:
        raise ProviderError("unsupported", "connector needs a.source: pubmed, clinicaltrials, chembl, biorxiv, npi, cms "
                                           "(paid: carbonarc with params paid=true)")
    schema = _schema_for_query(a)
    proc = _pick_processor(len(schema.get("properties") or {}), 1, a, want=params.get("processor"))
    data_sources = {}
    if free:
        data_sources["free"] = free
    if pay:
        data_sources["pay_per_use"] = pay
    body = {"advanced_settings": {"data_sources": data_sources}}
    _cost_note(proc, 1)
    out = _run_task(query, schema, proc, a, body_extra=body)
    content = out.get("content")
    if isinstance(content, dict) and isinstance(content.get("items"), list):
        results = content["items"]
    elif isinstance(content, list):
        results = content
    elif isinstance(content, dict):
        results = [content]
    else:
        results = [{"text": content}]
    if not results:
        raise ProviderError("empty", "connector task returned no results")
    mode = "connectors:" + ",".join(free + pay)
    return {"results": results, "mode": mode}


# --- company / people --------------------------------------------------------------------------------------------

COMPANY_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "Legal or trading name."},
        "domain": {"type": "string", "description": "Primary website domain."},
        "description": {"type": "string", "description": "One-sentence description."},
        "industry": {"type": "string", "description": "Primary industry or sector."},
        "hq_country": {"type": "string", "description": "Country of headquarters."},
        "hq_city": {"type": "string", "description": "City of headquarters."},
        "employees": {"type": "integer", "description": "Approximate employee count."},
        "founded": {"type": "integer", "description": "Year founded."},
        "revenue": {"type": "string", "description": "Latest revenue figure with year."},
        "funding": {"type": "string", "description": "Total funding or latest round with date."},
        "linkedin": {"type": "string", "description": "LinkedIn company page URL."},
        "twitter": {"type": "string", "description": "X/Twitter handle or URL."},
        "emails": {"type": "array", "items": {"type": "string"}, "description": "Public contact emails."},
        "phones": {"type": "array", "items": {"type": "string"}, "description": "Public phone numbers."},
        "tech": {"type": "array", "items": {"type": "string"}, "description": "Notable technologies used."},
    },
    "required": ["name", "domain", "description", "industry", "hq_country", "hq_city", "employees", "founded",
                 "revenue", "funding", "linkedin", "twitter", "emails", "phones", "tech"],
    "additionalProperties": False,
}

PERSON_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "Full name."},
        "title": {"type": "string", "description": "Current job title."},
        "company": {"type": "string", "description": "Current employer."},
        "domain": {"type": "string", "description": "Employer website domain."},
        "location": {"type": "string", "description": "City/country."},
        "linkedin": {"type": "string", "description": "LinkedIn profile URL."},
        "email": {"type": "string", "description": "Best public email."},
        "emails": {"type": "array", "items": {"type": "string"}, "description": "All known public emails."},
        "phones": {"type": "array", "items": {"type": "string"}, "description": "Public phone numbers."},
    },
    "required": ["name", "title", "company", "domain", "location", "linkedin", "email", "emails", "phones"],
    "additionalProperties": False,
}


def _entity_search(kind: str, a) -> dict:
    objective = (getattr(a, "query", None) or "").strip()
    if not objective:
        raise ProviderError("unsupported", f"{kind} search needs a.query")
    try:
        limit = int(getattr(a, "num", None) or 100)
    except (TypeError, ValueError):
        limit = 100
    limit = max(5, min(1000, limit))
    filters = getattr(a, "filters", None)
    if filters:
        objective += "\nFilters: " + json.dumps(filters, ensure_ascii=False)
        NOTES.append("parallel: Entity Search has no structured filter field; filters were folded into the objective")
    body = {"entity_type": "companies" if kind == "company" else "people",
            "objective": objective, "match_limit": limit}
    r = api("parallel", "POST", f"{FB}/findall/entity-search", body=body,
            timeout=getattr(a, "timeout", None) or 60)
    recs = []
    for e in r.get("entities") or []:
        url = e.get("url") or ""
        host = _domain(url) if url else ""
        rec = {"name": e.get("name") or "", "description": e.get("description") or "", "sources": [url] if url else []}
        if kind == "company":
            rec["domain"] = host
        elif "linkedin.com" in host:
            rec["linkedin"] = url
        else:
            rec["domain"] = host
        recs.append(_clean(rec))
    if not recs:
        raise ProviderError("empty", f"Entity Search returned 0 {kind} records")
    return {"records": recs, "mode": "entity-search"}


def _entity_input(kind: str, a) -> dict:
    if kind == "company":
        payload = _clean({"name": getattr(a, "name", None), "domain": getattr(a, "domain", None)})
        if not payload:
            raise ProviderError("unsupported", "company enrich needs a.domain or a.name")
    else:
        payload = _clean({"name": getattr(a, "name", None), "company": getattr(a, "company", None),
                          "linkedin_url": getattr(a, "linkedin_url", None), "email": getattr(a, "email", None)})
        if not payload:
            raise ProviderError("unsupported", "people enrich needs a.linkedin_url, a.email, or a.name + a.company")
    return payload


def _normalize_entity(kind: str, content: dict) -> dict:
    if kind == "company":
        rec = _clean({k: content.get(k) for k in
                      ("name", "domain", "description", "industry", "employees", "founded", "revenue", "funding")})
        hq = _clean({"country": content.get("hq_country"), "city": content.get("hq_city")})
        socials = _clean({"linkedin": content.get("linkedin"), "twitter": content.get("twitter")})
        if hq:
            rec["hq"] = hq
        if socials:
            rec["socials"] = socials
        for k in ("emails", "phones", "tech"):
            if content.get(k):
                rec[k] = content[k]
    else:
        rec = _clean({k: content.get(k) for k in
                      ("name", "title", "company", "domain", "location", "linkedin", "email")})
        for k in ("emails", "phones"):
            if content.get(k):
                rec[k] = content[k]
    return rec


def _entity_enrich(kind: str, a) -> dict:
    payload = _entity_input(kind, a)
    schema = COMPANY_SCHEMA if kind == "company" else PERSON_SCHEMA
    proc = _pick_processor(len(schema["properties"]), 1, a)
    _cost_note(proc, 1)
    out = _run_task(json.dumps(payload, ensure_ascii=False), schema, proc, a)
    content = out.get("content") if isinstance(out.get("content"), dict) else {}
    rec = _normalize_entity(kind, content)
    _conf, urls = _basis_meta(out, set(schema["properties"]))
    if urls:
        rec["sources"] = urls
    if not rec.get("name") and not rec.get("domain"):
        raise ProviderError("empty", f"{kind} enrich returned no usable record")
    return {"records": [rec], "mode": f"task-{proc}"}


def _action(a) -> str:
    action = (getattr(a, "action", None) or "search").strip().lower()
    if action not in ("search", "enrich"):
        raise ProviderError("unsupported", f"{action!r} is not an action; use search or enrich")
    return action


def parallel_company(a):
    return _entity_search("company", a) if _action(a) == "search" else _entity_enrich("company", a)


def parallel_people(a):
    return _entity_search("people", a) if _action(a) == "search" else _entity_enrich("people", a)


CAPS = {
    "decide": parallel_decide,
    "leads": parallel_leads,
    "enrich": parallel_enrich,
    "enrich_batch": parallel_enrich_batch,
    "connector": parallel_connector,
    "company": parallel_company,
    "people": parallel_people,
}

# job-handle prefix -> (op, finisher(id, max_wait))
JOBS = {
    "parallel-leads": ("leads", finish_parallel_leads),
}
