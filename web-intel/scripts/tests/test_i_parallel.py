"""Offline tests for wintel.i_parallel (Parallel professional adapters)."""
import json

import pytest

from wintel import i_parallel
from wscore.core import JobPending, ProviderError


COLUMNS = [
    {"name": "ceo_name", "description": "Name of the CEO", "type": "string"},
    {"name": "founding_year", "description": "Year the company was founded", "type": "string"},
]


@pytest.fixture(autouse=True)
def _clear_notes():
    i_parallel.NOTES.clear()
    yield
    i_parallel.NOTES.clear()


def _args(**kw):
    from wscore.testing import make_args
    base = dict(question=None, options=None, state=None, about=None, name=None, mode=None,
                action=None, domain=None, company=None, linkedin_url=None, email=None,
                columns=None, num=None, exclude=None, max_cost=None, generator=None,
                entity_type=None, conditions=None, include_unmatched=False, processor=None,
                source=None, params=None, filters=None, schema=None)
    base.update(kw)
    return make_args(**base)


# --- decide ------------------------------------------------------------------------------------------------------

def test_decide_noul(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/decisions", {
        "mode": "fast",
        "answers": {"has_cli": {"type": "noul", "noul": 0.98}},
        "citations": [{"url": "https://a.com/x", "title": "A"}, {"url": "https://a.com/x"}],
        "usage": {"input_tokens": 10, "output_tokens": 0},
    })
    res = i_parallel.parallel_decide(_args(question="Does Clay offer a CLI?", state={"company": "Clay"}))
    body = fake_http.calls[0]["body"]
    assert fake_http.calls[0]["url"] == "https://api.parallel.ai/v1/decisions"
    assert body == {"questions": {"decision": {"type": "noul", "instructions": "Does Clay offer a CLI?"}},
                    "mode": "fast", "state": {"company": "Clay"}}
    assert res["decision"] == 0.98
    assert res["citations"] == [{"title": "A", "url": "https://a.com/x"}, {"title": "", "url": "https://a.com/x"}]
    assert res["mode"] == "fast"


def test_decide_choice_options(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/decisions", {
        "mode": "fast",
        "answers": {"cli_availability": {"type": "choice", "choice": "documented",
                                         "probabilities": {"documented": 0.9, "unavailable": 0.1}}},
        "citations": [],
    })
    res = i_parallel.parallel_decide(_args(question="Is a CLI available?", name="cli_availability",
                                           options=["documented", "unavailable"]))
    q = fake_http.calls[0]["body"]["questions"]["cli_availability"]
    assert q["type"] == "choice"
    assert list(q["criteria"]) == ["documented", "unavailable"]
    assert res["decision"] == "documented"
    assert res["probabilities"] == {"documented": 0.9, "unavailable": 0.1}


def test_decide_schema_properties(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/decisions", {
        "mode": "fast",
        "answers": {"has_cli": {"type": "noul", "noul": 0.2},
                    "tier": {"type": "choice", "choice": "pro", "probabilities": {"free": 0.1, "pro": 0.9}}},
        "citations": [],
    })
    schema = {"type": "object", "properties": {
        "has_cli": {"type": "boolean", "description": "Offers a CLI"},
        "tier": {"type": "string", "enum": ["free", "pro"], "description": "Pricing tier"},
    }}
    res = i_parallel.parallel_decide(_args(question="Assess Clay", schema=schema))
    qs = fake_http.calls[0]["body"]["questions"]
    assert qs["has_cli"] == {"type": "noul", "instructions": "Offers a CLI"}
    assert qs["tier"]["type"] == "choice"
    assert list(qs["tier"]["criteria"]) == ["free", "pro"]
    assert res["decision"] == {"has_cli": 0.2, "tier": "pro"}


def test_decide_refusal(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/decisions",
                  {"mode": "fast", "answers": {"decision": {"type": "refusal"}}, "citations": []})
    res = i_parallel.parallel_decide(_args(question="Is it true?"))
    assert fake_http.calls[0]["body"]["state"] == {}  # state is required by the API
    assert res["decision"] == {"type": "refusal"}


def test_decide_empty_schema_needs_a_question():
    with pytest.raises(ProviderError) as ei:
        i_parallel.parallel_decide(_args(question="", schema={}))
    assert ei.value.kind == "unsupported"


# --- leads -------------------------------------------------------------------------------------------------------

def _leads_routes(fake_http):
    fake_http.add("POST", "/v1beta/findall/runs/find_1/enrich", {"status": "queued"})
    fake_http.add("POST", "/v1beta/findall/runs", {"findall_id": "find_1",
                                                   "status": {"status": "queued", "is_active": True}})
    fake_http.add("GET", "/v1beta/findall/runs/find_1/result", {
        "run": {"findall_id": "find_1", "status": {"status": "completed", "is_active": False,
                                                   "termination_reason": "match_limit_met"}},
        "candidates": [
            {"candidate_id": "c1", "name": "Acme", "url": "https://acme.com", "match_status": "matched",
             "output": {"matches_objective": {"value": "yes", "type": "match_condition", "is_matched": True},
                        "ceo_name": {"value": "Jane Doe", "type": "enrichment"},
                        "founding_year": {"value": "2019", "type": "enrichment"}},
             "basis": [{"field": "ceo_name", "citations": [{"url": "https://acme.com/about"}]},
                       {"field": "ceo_name.0", "citations": [{"url": "https://news.example/a"}]}]},
            {"candidate_id": "c2", "name": "Beta", "url": "https://beta.com", "match_status": "unmatched",
             "output": {}},
        ],
    })
    fake_http.add("GET", "/v1beta/findall/runs/find_1", {"status": {"status": "completed", "is_active": False}})


def test_leads_with_budget_and_exclusions(fake_http):
    _leads_routes(fake_http)
    a = _args(query="AI robotics companies in the US", columns=COLUMNS, num=10, max_cost=1.0,
              exclude=["Acme", "example.com"])
    res = i_parallel.parallel_leads(a)

    body = fake_http.calls[0]["body"]
    assert fake_http.calls[0]["url"] == "https://api.parallel.ai/v1beta/findall/runs"
    assert body["objective"] == "AI robotics companies in the US"
    assert body["entity_type"] == "companies"
    assert body["generator"] == "base"
    assert body["match_limit"] == 10
    assert body["match_conditions"] == [{"name": "matches_objective",
                                         "description": "AI robotics companies in the US"}]
    assert body["exclude_list"] == [{"name": "Acme", "url": ""},
                                    {"name": "example.com", "url": "https://example.com"}]

    enrich = fake_http.calls[1]
    assert enrich["url"].endswith("/v1beta/findall/runs/find_1/enrich")
    assert enrich["body"]["processor"] == "lite"  # 2 columns -> cheapest that fits
    assert enrich["body"]["output_schema"]["json_schema"]["properties"]["ceo_name"] == {
        "type": "string", "description": "Name of the CEO"}

    assert res["columns"] == ["name", "url", "ceo_name", "founding_year"]
    assert len(res["rows"]) == 1  # unmatched candidate dropped
    row = res["rows"][0]
    assert row["name"] == "Acme"
    assert row["ceo_name"] == "Jane Doe"
    assert row["founding_year"] == "2019"
    assert row["_sources"] == ["https://acme.com/about", "https://news.example/a"]
    assert res["mode"] == "findall-base"


def test_leads_default_preview_and_num_floor(fake_http):
    _leads_routes(fake_http)
    a = _args(query="roofing companies in Charlotte", num=2, columns=COLUMNS)
    i_parallel.parallel_leads(a)
    body = fake_http.calls[0]["body"]
    assert body["generator"] == "preview"
    assert body["match_limit"] == 5
    # no budget or generator: the preview stays at its $0.10 fee and enrichment is skipped
    assert not any("/enrich" in c["url"] for c in fake_http.calls)
    assert any("enrichment is skipped" in n for n in i_parallel.NOTES)


def test_leads_budget_chooses_cheapest_full_generator():
    gen, limit, eproc = i_parallel._leads_plan(10, 3, _args(max_cost=20.0))
    assert (gen, limit, eproc) == ("base", 10, "base")
    assert any("estimated $0.65" in n for n in i_parallel.NOTES)


def test_leads_plan_never_exceeds_budget():
    for budget in (0.10, 0.15, 0.20, 0.50, 1.0, 2.0, 5.0, 20.0):
        for ncols in (0, 2, 15):
            try:
                gen, limit, eproc = i_parallel._leads_plan(10, ncols, _args(max_cost=budget))
            except ProviderError as e:
                assert e.kind == "unsupported"
                continue
            fixed, per = i_parallel.FINDALL_GENERATORS[gen]
            eprice = i_parallel.TASK_PRICE[eproc] if eproc else 0.0
            assert limit >= 5
            assert fixed + (per + eprice) * limit <= budget + 1e-9


def test_leads_budget_cannot_cover_enrichment():
    # 15 columns need pro ($0.10/row); a $0.20 cap covers neither a full generator nor a 5-match preview
    with pytest.raises(ProviderError) as ei:
        i_parallel._leads_plan(10, 15, _args(max_cost=0.20))
    assert ei.value.kind == "unsupported"


def test_leads_budget_caps_match_limit_in_body(fake_http):
    _leads_routes(fake_http)
    a = _args(query="robotics companies", num=10, max_cost=0.50)  # no columns: no enrichment
    i_parallel.parallel_leads(a)
    body = fake_http.calls[0]["body"]
    assert body["generator"] == "base"
    assert body["match_limit"] == 8  # (0.50 - 0.25) / 0.03, below the requested 10
    assert not any("/enrich" in c["url"] for c in fake_http.calls)


def test_leads_enrichment_failure_returns_job_handle(fake_http):
    fake_http.add("POST", "/v1beta/findall/runs/find_1/enrich",
                  ProviderError("http", "422 invalid output schema"))
    fake_http.add("POST", "/v1beta/findall/runs", {"findall_id": "find_1",
                                                   "status": {"status": "queued", "is_active": True}})
    a = _args(query="AI robotics companies", columns=COLUMNS, num=10, max_cost=1.0)
    with pytest.raises(JobPending) as ei:
        i_parallel.parallel_leads(a)
    assert ei.value.handle == "parallel-leads:find_1"
    assert any("enrichment failed" in n and "find_1" in n for n in i_parallel.NOTES)


def test_leads_enrichment_schema_is_complete():
    cols = [{"name": "tags", "description": "Tags", "type": "array"},
            {"name": "meta", "description": "Metadata", "type": "object"}]
    schema = i_parallel.schema_from_columns(cols)
    assert schema["properties"]["tags"]["items"] == {"type": "string"}
    assert schema["properties"]["meta"]["properties"] == {}


def test_leads_columns_do_not_clobber_name_and_url(fake_http):
    _leads_routes(fake_http)
    cols = [{"name": "name", "description": "Name", "type": "string"},
            {"name": "url", "description": "URL", "type": "string"},
            {"name": "ceo_name", "description": "CEO", "type": "string"}]
    res = i_parallel._leads_result("find_1", cols, 10, "findall-base")
    assert res["columns"] == ["name", "url", "ceo_name"]
    assert res["rows"][0]["name"] == "Acme"
    assert res["rows"][0]["url"] == "https://acme.com"


def test_leads_explicit_generator_over_budget():
    with pytest.raises(ProviderError) as ei:
        i_parallel._leads_plan(10, 0, _args(generator="pro", max_cost=1.0))
    assert ei.value.kind == "unsupported"


def test_leads_finisher(fake_http):
    _leads_routes(fake_http)
    assert i_parallel.JOBS["parallel-leads"][0] == "leads"
    res = i_parallel.finish_parallel_leads("find_1", 10)
    assert res["columns"] == ["name", "url", "ceo_name", "founding_year"]
    assert res["rows"][0]["ceo_name"] == "Jane Doe"


def test_job_handle_rejects_unsafe_id(fake_http):
    with pytest.raises(ProviderError) as ei:
        i_parallel.finish_parallel_leads("../../etc/passwd", 10)
    assert ei.value.kind == "unsupported"
    assert fake_http.calls == []


# --- enrich ------------------------------------------------------------------------------------------------------

def _task_routes(fake_http, content, basis=None, run_id="trun_1"):
    fake_http.add("POST", "/v1/tasks/runs", {"run_id": run_id, "status": "queued"})
    fake_http.add("GET", f"/v1/tasks/runs/{run_id}/result",
                  {"run": {"run_id": run_id, "status": "completed"},
                   "output": {"content": content, "basis": basis or []}})
    fake_http.add("GET", f"/v1/tasks/runs/{run_id}", {"run_id": run_id, "status": "completed"})


def test_enrich_task_run(fake_http):
    _task_routes(fake_http,
                 {"ceo_name": "Jane Doe", "founding_year": "2019"},
                 [{"field": "ceo_name", "confidence": "high",
                   "citations": [{"url": "https://acme.com/about", "title": "About"}]},
                  {"field": "founding_year", "confidence": "medium", "citations": []}])
    row = {"name": "Acme", "domain": "acme.com"}
    res = i_parallel.parallel_enrich(row, COLUMNS, _args())

    body = fake_http.calls[0]["body"]
    assert fake_http.calls[0]["url"] == "https://api.parallel.ai/v1/tasks/runs"
    assert body["processor"] == "lite"  # 2 columns -> cheapest that fits
    assert body["input"] == json.dumps(row)
    props = body["task_spec"]["output_schema"]["json_schema"]["properties"]
    assert props["ceo_name"] == {"type": "string", "description": "Name of the CEO"}
    assert body["task_spec"]["output_schema"]["type"] == "json"
    assert res["ceo_name"] == "Jane Doe"
    assert res["_confidence"] == {"ceo_name": "high", "founding_year": "medium"}
    assert res["_sources"] == ["https://acme.com/about"]


def test_enrich_processor_by_field_count_and_ultra_gate(fake_http):
    many = [{"name": f"f{i}", "description": f"field {i}", "type": "string"} for i in range(12)]
    _task_routes(fake_http, {f"f{i}": "x" for i in range(12)})
    i_parallel.parallel_enrich({"domain": "acme.com"}, many, _args(processor="ultra"))
    # ultra without a.max_cost is refused and pro is used
    assert fake_http.calls[0]["body"]["processor"] == "pro"
    assert any("ultra" in n and "max_cost" in n for n in i_parallel.NOTES)


def test_enrich_max_cost_too_small():
    with pytest.raises(ProviderError) as ei:
        i_parallel._pick_processor(1, 1000, _args(max_cost=0.001))
    assert ei.value.kind == "unsupported"


def test_ultra_gate_treats_empty_cap_as_missing():
    assert i_parallel._pick_processor(1, 1, _args(processor="ultra", max_cost="")) == "pro"


# --- enrich_batch ------------------------------------------------------------------------------------------------

def test_enrich_batch_groups(fake_http):
    fake_http.add("POST", "/v1/tasks/groups/grp_1/runs",
                  {"status": {"is_active": True}, "run_ids": ["trun_a", "trun_b"],
                   "run_cursor": "", "event_cursor": ""})
    fake_http.add("POST", "/v1/tasks/groups", {"taskgroup_id": "grp_1",
                                               "status": {"is_active": True}})
    fake_http.add("GET", "/v1/tasks/groups/grp_1", {"status": {"is_active": False}})
    fake_http.add("GET", "/v1/tasks/runs/trun_a/result",
                  {"output": {"content": {"ceo_name": "A"}, "basis": []}})
    fake_http.add("GET", "/v1/tasks/runs/trun_a", {"run_id": "trun_a", "status": "completed"})
    fake_http.add("GET", "/v1/tasks/runs/trun_b/result",
                  {"output": {"content": {"ceo_name": "B"}, "basis": []}})
    fake_http.add("GET", "/v1/tasks/runs/trun_b", {"run_id": "trun_b", "status": "completed"})

    rows = [{"domain": "a.com"}, {"domain": "b.com"}]
    res = i_parallel.parallel_enrich_batch(rows, COLUMNS[:1], _args())
    assert [r["ceo_name"] for r in res] == ["A", "B"]

    add = [c for c in fake_http.calls if c["url"].endswith("/groups/grp_1/runs")][0]
    assert add["body"]["default_task_spec"]["output_schema"]["json_schema"]["properties"]["ceo_name"]
    assert add["body"]["inputs"] == [{"input": json.dumps({"domain": "a.com"}), "processor": "lite"},
                                     {"input": json.dumps({"domain": "b.com"}), "processor": "lite"}]


# --- connector ---------------------------------------------------------------------------------------------------

def test_connector_free_sources(fake_http):
    _task_routes(fake_http, {"answer": "Two trials mention it."})
    a = _args(query="GLP-1 trials for obesity", source="pubmed,clinicaltrials", params={})
    res = i_parallel.parallel_connector(a)
    body = fake_http.calls[0]["body"]
    assert body["advanced_settings"] == {"data_sources": {"free": ["pubmed", "clinical_trials"]}}
    assert body["input"] == "GLP-1 trials for obesity"
    assert res["results"] == [{"answer": "Two trials mention it."}]
    assert res["mode"] == "connectors:pubmed,clinical_trials"


def test_connector_paid_gate(fake_http):
    _task_routes(fake_http, {"answer": "x"})
    res = i_parallel.parallel_connector(_args(query="q", source="carbonarc", params={"paid": True}))
    assert fake_http.calls[0]["body"]["advanced_settings"] == {"data_sources": {"pay_per_use": ["carbonarc"]}}
    assert res["mode"] == "connectors:carbonarc"


def test_connector_paid_skipped_without_flag(fake_http):
    _task_routes(fake_http, {"answer": "x"})
    i_parallel.parallel_connector(_args(query="q", source="carbonarc,pubmed", params={}))
    assert fake_http.calls[0]["body"]["advanced_settings"] == {"data_sources": {"free": ["pubmed"]}}
    assert any("carbonarc" in n and "paid" in n for n in i_parallel.NOTES)


def test_connector_explicit_processor_respects_max_cost(fake_http):
    _task_routes(fake_http, {"answer": "x"})
    a = _args(query="q", source="pubmed", params={"processor": "pro"}, max_cost=0.01)
    i_parallel.parallel_connector(a)
    assert fake_http.calls[0]["body"]["processor"] == "lite"
    assert any("exceeds a.max_cost" in n for n in i_parallel.NOTES)


# --- company / people --------------------------------------------------------------------------------------------

def test_company_search_entity_search(fake_http):
    fake_http.add("POST", "/v1beta/findall/entity-search", {
        "entity_set_id": "entity_set_1",
        "entities": [{"name": "Figure AI", "url": "https://www.figure.ai",
                      "description": "AI robotics company"}],
    })
    a = _args(action="search", query="AI robotics startups", num=50, filters={"location": "US"})
    res = i_parallel.parallel_company(a)
    body = fake_http.calls[0]["body"]
    assert body["entity_type"] == "companies"
    assert body["match_limit"] == 50
    assert body["objective"].startswith("AI robotics startups")
    assert '"location": "US"' in body["objective"]
    assert res["mode"] == "entity-search"
    assert res["records"] == [{"name": "Figure AI", "description": "AI robotics company",
                               "sources": ["https://www.figure.ai"], "domain": "figure.ai"}]


def test_people_search_entity_search(fake_http):
    fake_http.add("POST", "/v1beta/findall/entity-search", {
        "entities": [{"name": "Jane Doe", "url": "https://www.linkedin.com/in/janedoe",
                      "description": "CTO"}],
    })
    res = i_parallel.parallel_people(_args(action="search", query="CTOs at robotics startups"))
    assert fake_http.calls[0]["body"]["entity_type"] == "people"
    assert res["records"][0]["linkedin"] == "https://www.linkedin.com/in/janedoe"


def test_company_enrich_task(fake_http):
    _task_routes(fake_http, {
        "name": "Acme", "domain": "acme.com", "description": "Robots", "industry": "Robotics",
        "hq_country": "US", "hq_city": "Austin", "employees": 50, "founded": 2019,
        "revenue": "$10M (2025)", "funding": "$5M seed", "linkedin": "https://linkedin.com/company/acme",
        "twitter": "@acme", "emails": ["hi@acme.com"], "phones": [], "tech": ["Python"],
    }, [{"field": "name", "citations": [{"url": "https://acme.com"}]}])
    res = i_parallel.parallel_company(_args(action="enrich", domain="acme.com", max_cost=0.10))
    body = fake_http.calls[0]["body"]
    assert body["input"] == json.dumps({"domain": "acme.com"})
    assert body["processor"] == "pro"  # 15 fields; allowed because the cap is explicit
    rec = res["records"][0]
    assert rec["hq"] == {"country": "US", "city": "Austin"}
    assert rec["socials"] == {"linkedin": "https://linkedin.com/company/acme", "twitter": "@acme"}
    assert rec["sources"] == ["https://acme.com"]
    assert res["mode"] == "task-pro"


def test_company_enrich_default_refused_over_cap():
    with pytest.raises(ProviderError) as ei:
        i_parallel.parallel_company(_args(action="enrich", domain="acme.com"))
    assert ei.value.kind == "unsupported"
    assert "max_cost" in ei.value.msg


def test_enrich_default_cap_refuses_many_rows():
    with pytest.raises(ProviderError) as ei:
        i_parallel._pick_processor(1, 100, _args())
    assert ei.value.kind == "unsupported"
    assert "default" in ei.value.msg


def test_enrich_refuses_over_default_cap_before_http(fake_http):
    many = [{"name": f"f{i}", "description": f"field {i}", "type": "string"} for i in range(12)]
    with pytest.raises(ProviderError) as ei:
        i_parallel.parallel_enrich({"domain": "acme.com"}, many, _args())
    assert ei.value.kind == "unsupported"
    assert fake_http.calls == []


def test_budget_non_numeric_raises_provider_error():
    with pytest.raises(ProviderError) as ei:
        i_parallel._budget(_args(max_cost="not-a-number"))
    assert ei.value.kind == "unsupported"


def test_budget_env_non_numeric_raises_provider_error(monkeypatch):
    monkeypatch.setattr(i_parallel, "cfg",
                        lambda name, default="": "not-a-number" if name == "WS_PARALLEL_LEADS_BUDGET" else default)
    with pytest.raises(ProviderError) as ei:
        i_parallel._budget(_args())
    assert ei.value.kind == "unsupported"


def test_pick_processor_non_numeric_cap_raises_provider_error():
    with pytest.raises(ProviderError) as ei:
        i_parallel._pick_processor(1, 1, _args(max_cost="not-a-number"))
    assert ei.value.kind == "unsupported"


def test_people_enrich_requires_identifier():
    with pytest.raises(ProviderError) as ei:
        i_parallel.parallel_people(_args(action="enrich"))
    assert ei.value.kind == "unsupported"


def test_unknown_action():
    with pytest.raises(ProviderError) as ei:
        i_parallel.parallel_company(_args(action="delete", domain="acme.com"))
    assert ei.value.kind == "unsupported"


# --- constants / wiring -------------------------------------------------------------------------------------------

def test_caps_and_jobs():
    assert set(i_parallel.CAPS) == {"decide", "leads", "enrich", "enrich_batch", "connector", "company", "people"}
    assert i_parallel.JOBS["parallel-leads"][0] == "leads"


def test_max_wait_zero_is_a_real_value():
    """0 means check once and hand back the job handle; it must not fall back to the default wait."""
    assert i_parallel._max_wait(_args(max_wait=0), 600) == 0
    assert i_parallel._max_wait(_args(max_wait=None), 600) == 600
    assert i_parallel._max_wait(_args(max_wait="12.5"), 600) == 12.5
