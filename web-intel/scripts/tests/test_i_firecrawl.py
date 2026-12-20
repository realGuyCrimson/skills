"""Offline tests for wintel.i_firecrawl (professional Firecrawl adapters)."""
from __future__ import annotations

import json

import pytest

from wintel import i_firecrawl as fc
from wscore.core import NOTES, JobPending, ProviderError
from wscore.testing import make_args


def _alex_tool(provider="apollo", capability="people/search", **kw):
    tool = {"provider": provider, "capability": capability, "description": "Search people",
            "creditsCost": 0, "perRecord": False,
            "options": [{"name": "query", "type": "string"}, {"name": "person_titles", "type": "array"},
                        {"name": "person_locations", "type": "array"}, {"name": "limit", "type": "integer"}]}
    tool.update(kw)
    return tool


def _alex_reply(data):
    return {"success": True, "data": {"alexandria": [{"data": data}], "creditsCost": 1}}


def _parse_opts(body: bytes) -> dict:
    return json.loads(body.split(b'name="options"\r\n\r\n', 1)[1].split(b"\r\n--", 1)[0])


def _fake_parse(monkeypatch, response):
    seen = {}

    def fake_send(url, body, content_type, headers, timeout):
        seen.update(url=url, body=body, content_type=content_type, headers=headers, timeout=timeout)
        return response

    monkeypatch.setattr(fc, "_send_multipart", fake_send)
    return seen


def test_extract_builds_json_format_body(fake_http):
    fake_http.add("POST", "v2/scrape", {"success": True, "data": {"json": {"price": 3}}})
    a = make_args(schema={"type": "object", "properties": {"price": {"type": "number"}}}, prompt="the price")
    assert fc.firecrawl_extract("https://shop.test/x", a) == {"price": 3}
    body = fake_http.calls[0]["body"]
    assert fake_http.calls[0]["url"] == "https://api.firecrawl.dev/v2/scrape"
    assert body == {"url": "https://shop.test/x", "onlyMainContent": False,
                    "formats": [{"type": "json", "schema": {"type": "object", "properties": {"price": {"type": "number"}}},
                                 "prompt": "the price"}]}


def test_firecrawl_routed_url_matching_and_lookalikes():
    assert fc.firecrawl_routed_url("https://www.linkedin.com/in/alice") == ("LinkedIn profile", 40)
    assert fc.firecrawl_routed_url("https://linkedin.com/company/acme") == ("LinkedIn company page", 40)
    assert fc.firecrawl_routed_url("https://www.linkedin.com/posts/abc") == ("LinkedIn post", 2)
    assert fc.firecrawl_routed_url("https://www.linkedin.com/pulse/some-title") == ("LinkedIn post", 2)
    assert fc.firecrawl_routed_url("https://www.linkedin.com/feed/update/urn:li:activity:1") == ("LinkedIn post", 2)
    assert fc.firecrawl_routed_url("https://www.linkedin.com./in/alice") == ("LinkedIn profile", 40)
    assert fc.firecrawl_routed_url("https://x.com./a/status/1") == ("X/Twitter post or profile", 5)
    assert fc.firecrawl_routed_url("https://www.instagram.com/alice/") == ("Instagram", 21)
    assert fc.firecrawl_routed_url("https://www.tiktok.com/@a/video/1") == ("TikTok video", 30)
    assert fc.firecrawl_routed_url("https://x.com/a/status/1") == ("X/Twitter post or profile", 5)
    assert fc.firecrawl_routed_url("https://mobile.twitter.com/a") == ("X/Twitter post or profile", 5)
    for url in ("https://notlinkedin.com/in/alice", "https://linkedin.com.evil.test/in/alice",
                "https://notx.com/a", "https://x.com.evil.test/a", "https://evil.test/?u=https://x.com/a",
                "https://linkedin.com/jobs/view/abc"):
        assert fc.firecrawl_routed_url(url) is None
    assert "44 credits" in fc.firecrawl_routed_note("https://www.linkedin.com/in/alice",
                                                   fc.firecrawl_routed_url("https://www.linkedin.com/in/alice"))
    assert "2 credits" in fc.firecrawl_routed_note("https://www.linkedin.com/posts/abc",
                                                   fc.firecrawl_routed_url("https://www.linkedin.com/posts/abc"))
    assert "6 credits" in fc.firecrawl_routed_note("https://www.linkedin.com/posts/abc",
                                                   fc.firecrawl_routed_url("https://www.linkedin.com/posts/abc"))


def test_extract_notes_provider_routed_url(fake_http):
    NOTES.clear()
    fake_http.add("POST", "v2/scrape", {"success": True, "data": {"json": {"a": 1}}})
    assert fc.firecrawl_extract("https://www.linkedin.com/company/acme", make_args(prompt="x")) == {"a": 1}
    assert any("provider-routed URL" in n and "40 credits" in n and "44 credits" in n for n in NOTES)


def test_extract_zdr_and_redact_flags(fake_http):
    NOTES.clear()
    fake_http.add("POST", "v2/scrape", {"success": True, "data": {"json": [{"a": 1}]}})
    a = make_args(prompt="rows", zdr=True, redact_pii={"mode": "fast"})
    assert fc.firecrawl_extract("https://shop.test/x", a) == [{"a": 1}]
    body = fake_http.calls[0]["body"]
    assert body["formats"] == [{"type": "json", "prompt": "rows"}]
    assert body["zeroDataRetention"] is True and body["redactPII"] == {"mode": "fast"}
    assert any("zeroDataRetention" in n for n in NOTES) and any("redactPII" in n for n in NOTES)


@pytest.mark.parametrize("kw", [{"zdr": True}, {"redact_pii": True}, {"redact_pii": {"mode": "fast"}}])
def test_extract_routed_url_rejects_zdr_and_redact_before_request(fake_http, kw):
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_extract("https://www.linkedin.com/in/alice", make_args(prompt="x", **kw))
    assert e.value.kind == "unsupported"
    assert "provider-routed" in e.value.msg and "linkedin.com/in/alice" in e.value.msg
    assert fake_http.calls == []


def test_extract_needs_schema_or_prompt():
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_extract("https://x.test", make_args())
    assert e.value.kind == "unsupported"


def test_parse_multipart_upload(monkeypatch, tmp_path):
    NOTES.clear()
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4 hello")
    seen = {}

    def fake_send(url, body, content_type, headers, timeout):
        seen.update(url=url, body=body, content_type=content_type, headers=headers, timeout=timeout)
        return {"success": True, "data": {"markdown": "# Annual report", "metadata": {
            "title": "Annual Report", "numPages": 3, "totalPages": 5},
            "pages": [{"pageNumber": 1, "markdown": "# Annual report"}]}}

    monkeypatch.setattr(fc, "_send_multipart", fake_send)
    a = make_args(fmt="markdown", ocr=True, max_pages=5, pages=True, timeout=60)
    out = fc.firecrawl_parse(str(pdf), a)
    assert out["content"] == "# Annual report" and out["title"] == "Annual Report"
    assert out["num_pages"] == 3 and out["total_pages"] == 5 and out["truncated"] is True
    assert seen["url"] == "https://api.firecrawl.dev/v2/parse"
    assert seen["content_type"].startswith("multipart/form-data; boundary=")
    assert seen["headers"]["Authorization"].startswith("Bearer ")
    assert b'filename="report.pdf"' in seen["body"] and b"%PDF-1.4 hello" in seen["body"]
    opts = json.loads(seen["body"].split(b'name="options"\r\n\r\n', 1)[1].split(b"\r\n--", 1)[0])
    assert opts["formats"] == ["markdown"]
    assert opts["parsers"] == [{"type": "pdf", "mode": "ocr", "maxPages": 5, "pages": True}]
    assert opts["timeout"] == 60000
    assert any("1 credit per PDF page" in n for n in NOTES)


def test_parse_rejects_missing_file(tmp_path):
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_parse(str(tmp_path / "nope.pdf"), make_args())
    assert e.value.kind == "unsupported"


def test_monitor_create(fake_http):
    NOTES.clear()
    fake_http.add("POST", "v2/monitor", {"success": True, "data": {
        "id": "mon1", "status": "active", "schedule": {"cron": "*/30 * * * *", "timezone": "UTC"},
        "targets": [{"type": "scrape", "urls": ["https://news.ycombinator.com"]}],
        "goal": "new AI story", "estimatedCreditsPerMonth": 2880}})
    a = make_args(target="https://news.ycombinator.com", schedule="every 30 minutes",
                  goal="new AI story", webhook="https://hook.test/fc", email="alerts@test.com", name="HN")
    out = fc.firecrawl_monitor("create", a)
    body = fake_http.calls[0]["body"]
    assert fake_http.calls[0]["url"] == "https://api.firecrawl.dev/v2/monitor"
    assert body == {"name": "HN", "schedule": {"text": "every 30 minutes", "timezone": "UTC"},
                    "targets": [{"type": "scrape", "urls": ["https://news.ycombinator.com"]}],
                    "goal": "new AI story", "webhook": {"url": "https://hook.test/fc"},
                    "notification": {"email": {"enabled": True, "recipients": ["alerts@test.com"],
                                               "includeDiffs": False}}}
    assert out["id"] == "mon1" and out["target"] == "https://news.ycombinator.com"
    assert out["estimated_credits_per_month"] == 2880
    assert any("monitor checks bill" in n for n in NOTES)


def test_monitor_web_scale_target(fake_http):
    fake_http.add("POST", "v2/monitor", {"success": True, "data": {
        "id": "mon2", "status": "active", "schedule": {"cron": "0 * * * *"},
        "targets": [{"type": "search", "queries": ["ai agents", "llm tools"]}], "goal": "new entrants"}})
    a = make_args(target="ai agents", queries="ai agents,llm tools", schedule="0 * * * *",
                  goal="new entrants", search_window="24h", max_results=20)
    out = fc.firecrawl_monitor("create", a)
    target = fake_http.calls[0]["body"]["targets"][0]
    assert target == {"type": "search", "queries": ["ai agents", "llm tools"],
                      "searchWindow": "24h", "maxResults": 20}
    assert out["target"] == "ai agents | llm tools" and out["schedule"] == "0 * * * *"


def test_monitor_crawl_target(fake_http):
    fake_http.add("POST", "v2/monitor", {"success": True, "data": {"id": "mon3", "status": "active",
                                                                  "schedule": {"cron": "7-59/15 * * * *"}}})
    a = make_args(target="https://docs.test", target_kind="crawl", schedule="7-59/15 * * * *",
                  crawl_limit=100, goal="docs change", judge=False)
    fc.firecrawl_monitor("create", a)
    body = fake_http.calls[0]["body"]
    assert body["targets"] == [{"type": "crawl", "url": "https://docs.test",
                                "crawlOptions": {"limit": 100}}]
    assert body["schedule"] == {"cron": "7-59/15 * * * *", "timezone": "UTC"}
    assert body["judgeEnabled"] is False


def test_monitor_list_get_delete_run_events(fake_http):
    fake_http.add("GET", "v2/monitor/mon1/checks", {"success": True, "data": [
        {"id": "chk1", "monitorId": "mon1", "status": "completed", "actualCredits": 2,
         "summary": {"totalPages": 1, "changed": 1},
         "pages": [{"url": "https://a.test", "status": "changed",
                    "judgment": {"meaningful": True, "reason": "price"}}]}]})
    checks = fc.firecrawl_monitor("events", make_args(id="mon1", limit=5))
    assert fake_http.calls[0]["params"] == {"limit": 5}
    assert checks[0]["status"] == "completed" and checks[0]["pages"][0]["meaningful"] is True

    fake_http.add("GET", "v2/monitor/mon1", {"success": True, "data": {
        "id": "mon1", "status": "active", "schedule": {"cron": "0 * * * *"},
        "targets": [{"type": "scrape", "urls": ["https://a.test"]}]}})
    got = fc.firecrawl_monitor("get", make_args(id="mon1"))
    assert got["id"] == "mon1" and got["schedule"] == "0 * * * *"

    fake_http.add("GET", "v2/monitor", {"success": True, "data": [
        {"id": "mon1", "status": "active", "schedule": {"cron": "0 * * * *"},
         "targets": [{"type": "crawl", "url": "https://a.test"}]}]})
    rows = fc.firecrawl_monitor("list", make_args(limit=10, offset=0))
    assert fake_http.calls[-1]["params"] == {"limit": 10, "offset": 0}
    assert rows[0]["target"] == "https://a.test"

    fake_http.add("POST", "v2/monitor/mon1/run", {"success": True, "id": "mon1", "data": {
        "id": "chk9", "monitorId": "mon1", "status": "queued"}})
    ran = fc.firecrawl_monitor("run", make_args(id="mon1"))
    assert ran["id"] == "mon1" and ran["events"][0]["id"] == "chk9"

    fake_http.add("DELETE", "v2/monitor/mon1", {"success": True})
    assert fc.firecrawl_monitor("delete", make_args(id="mon1"))["status"] == "deleted"


def test_alexandria_is_opt_in():
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_people(make_args(query="cto"))
    assert e.value.kind == "unsupported"
    assert e.value.msg.startswith("Alexandria is opt-in:")


def test_alexandria_env_flag(monkeypatch):
    monkeypatch.setenv("WS_FIRECRAWL_ALEXANDRIA", "1")
    assert fc._alex_on(make_args()) is True


def test_people_search_uses_discovered_tool(fake_http):
    NOTES.clear()
    fake_http.add("POST", "v2/search", {"success": True, "data": {"tools": [
        _alex_tool(),
        {"provider": "sec-gov", "capability": "filings/search", "description": "SEC filings"}]}})
    fake_http.add("POST", "v2/scrape", _alex_reply({"people": [{
        "full_name": "Ada Lovelace", "job_title": "CTO", "organization": {"name": "Analytical Engines",
        "domain": "analytical.test"}, "location": {"city": "London", "country": "UK"},
        "linkedin_url": "https://linkedin.test/ada", "email": "ada@analytical.test"}]}))
    a = make_args(alexandria=True, action="search", query="cto fintech", num=5,
                  filters={"title": "CTO", "location": "Berlin"})
    out = fc.firecrawl_people(a)
    disc = fake_http.calls[0]["body"]
    assert disc == {"query": "cto fintech", "sources": ["alexandria"], "limit": 10,
                    "toolDetail": "full", "domainTools": False}
    exec_body = fake_http.calls[1]["body"]["alexandria"]
    assert exec_body == {"provider": "apollo", "capability": "people/search",
                         "options": {"query": "cto fintech", "person_titles": ["CTO"],
                                     "person_locations": ["Berlin"], "limit": 5}}
    rec = out["records"][0]
    assert rec["name"] == "Ada Lovelace" and rec["title"] == "CTO"
    assert rec["company"] == "Analytical Engines" and rec["domain"] == "analytical.test"
    assert rec["email"] == "ada@analytical.test" and rec["location"] == "London, UK"
    assert out["mode"] == "alexandria:apollo/people/search"
    assert any("0 credits per call" in n for n in NOTES)


def test_company_enrich_pinned_tool(fake_http):
    fake_http.add("POST", "v2/scrape", _alex_reply({"companies": [{
        "name": "Example Corp", "website": "https://www.example.com", "industry": "Software",
        "headquarters": {"city": "San Francisco", "country": "US"}, "employee_count": "120",
        "founded_year": 2018, "tech_stack": ["python", "postgres"]}]}))
    a = make_args(alexandria=True, action="enrich", domain="example.com", name="Example",
                  alex_provider="apollo", alex_capability="companies/enrich")
    out = fc.firecrawl_company(a)
    assert len(fake_http.calls) == 1  # pinned: no discovery
    opts = fake_http.calls[0]["body"]["alexandria"]["options"]
    assert opts == {"domain": "example.com", "name": "Example"}
    rec = out["records"][0]
    assert rec["name"] == "Example Corp" and rec["domain"] == "example.com"
    assert rec["hq"] == {"country": "US", "city": "San Francisco"} and rec["employees"] == 120
    assert rec["tech"] == ["python", "postgres"]


def test_company_search_maps_filters(fake_http):
    tool = _alex_tool(provider="cognism", capability="companies/search", description="Search companies",
                      options=[{"name": "query", "type": "string"}, {"name": "industries", "type": "array"},
                               {"name": "locations", "type": "array"},
                               {"name": "employee_count", "type": "array"},
                               {"name": "limit", "type": "integer"}])
    fake_http.add("POST", "v2/search", {"success": True, "data": {"tools": [tool]}})
    fake_http.add("POST", "v2/scrape", _alex_reply({"companies": [{"name": "Acme", "domain": "acme.test"}]}))
    a = make_args(alexandria=True, action="search", query="fintech", num=4,
                  filters={"industry": "fintech", "location": "US", "employees": "100-500"})
    out = fc.firecrawl_company(a)
    opts = fake_http.calls[1]["body"]["alexandria"]["options"]
    assert opts == {"query": "fintech", "industries": ["fintech"], "locations": ["US"],
                    "employee_count": ["100-500"], "limit": 4}
    assert out["records"][0]["domain"] == "acme.test"


def test_connector_matches_source(fake_http):
    fake_http.add("POST", "v2/search", {"success": True, "data": {"tools": [
        _alex_tool(provider="pubmed", capability="papers/search", description="PubMed papers"),
        _alex_tool(provider="particle", capability="podcasts/episodes/search", description="Podcasts")]}})
    fake_http.add("POST", "v2/scrape", _alex_reply({"results": [{"pmid": "1", "title": "A paper"}]}))
    a = make_args(alexandria=True, source="pubmed", query="crispr", num=3)
    out = fc.firecrawl_connector(a)
    assert fake_http.calls[1]["body"]["alexandria"]["provider"] == "pubmed"
    assert out["results"] == [{"pmid": "1", "title": "A paper"}]


def test_connector_rejects_unknown_source(fake_http):
    fake_http.add("POST", "v2/search", {"success": True, "data": {"tools": [
        _alex_tool(provider="particle", capability="podcasts/episodes/search")]}})
    a = make_args(alexandria=True, source="nosuchtool", query="x")
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_connector(a)
    assert e.value.kind == "unsupported"


def test_scholar_search_params_and_mapping(fake_http):
    fake_http.add("GET", "v2/search/research/papers", {"success": True, "results": [{
        "paperId": "201", "primaryId": "arxiv:2105.05233", "ids": {"arxiv": ["2105.05233"]},
        "title": "Diffusion Models Beat GANs", "abstract": "We show " + "x" * 500,
        "authors": ["Prafulla Dhariwal", "Alex Nichol"], "createdDate": "2021-05-11",
        "updateDate": "2021-06-01", "score": 0.01}]})
    a = make_args(query="diffusion", num=5, authors=["Dhariwal"], since="2020", until="2021-12-31",
                  sort="date_desc")
    out = fc.firecrawl_scholar(a)
    call = fake_http.calls[0]
    assert call["url"] == "https://api.firecrawl.dev/v2/search/research/papers"
    assert call["params"] == {"query": "diffusion", "k": 5, "authors": ["Dhariwal"],
                              "from": "2020-01-01", "to": "2021-12-31", "sort": "date_desc"}
    row = out["results"][0]
    assert row["year"] == 2021 and row["url"] == "https://arxiv.org/abs/2105.05233"
    assert row["pdf_url"] == "https://arxiv.org/pdf/2105.05233" and row["doi"] is None
    assert len(row["snippet"]) <= 400


def test_scholar_read_passages(fake_http):
    fake_http.add("GET", "papers/arxiv:1706.03762", {"success": True, "paper": {
        "paperId": "1", "ids": {"arxiv": ["1706.03762"]}, "title": "Attention",
        "abstract": "abstract", "authors": "Ashish Vaswani, Noam Shazeer", "createdDate": "2017-06-12"},
        "passages": [{"text": "first passage", "score": 0.9}, {"text": "second", "score": 0.5}]})
    a = make_args(query="attention mechanism", num=4)
    out = fc.firecrawl_scholar_read("https://arxiv.org/abs/1706.03762", a)
    assert fake_http.calls[0]["url"] == "https://api.firecrawl.dev/v2/search/research/papers/arxiv:1706.03762"
    assert fake_http.calls[0]["params"] == {"query": "attention mechanism", "k": 4}
    assert out["content"] == "first passage\n\nsecond"
    assert out["passages"] == ["first passage", "second"] and out["year"] == 2017
    assert out["mode"] == "read"


def test_scholar_read_related_mode(fake_http):
    fake_http.add("GET", "papers/arxiv:1706.03762/similar", {"success": True, "results": [{
        "paperId": "2", "primaryId": "doi:10.1/abc", "ids": {"doi": ["10.1/abc"]},
        "title": "Later work", "abstract": "a", "authors": ["X"], "createdDate": "2020-01-01"}]})
    a = make_args(mode="citers", intent="efficient attention", num=6)
    out = fc.firecrawl_scholar_read("arxiv:1706.03762", a)
    assert fake_http.calls[0]["url"].endswith("/papers/arxiv:1706.03762/similar")
    assert fake_http.calls[0]["params"] == {"intent": "efficient attention", "mode": "citers", "k": 6}
    assert out["results"][0]["doi"] == "10.1/abc" and out["mode"] == "citers"


def test_leads_needs_a_cost_cap():
    a = make_args(columns=[{"name": "name", "type": "string"}])
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_leads(a)
    assert e.value.kind == "unsupported"


def test_leads_runs_agent_and_parses_rows(fake_http):
    NOTES.clear()
    fake_http.add("POST", "v2/agent", {"success": True, "id": "ag1", "status": "processing"})
    fake_http.add("GET", "v2/agent/ag1", {"success": True, "status": "completed", "data": {"rows": [
        {"name": "Acme", "title": "CTO", "_sources": ["https://acme.test/about"]}]}})
    a = make_args(query="fintech CTOs", num=2, max_cost=0.01, max_wait=10,
                  columns=[{"name": "name", "description": "company", "type": "string"},
                           {"name": "title", "type": "string"}])
    out = fc.firecrawl_leads(a)
    body = fake_http.calls[0]["body"]
    assert body["maxCredits"] == 2
    assert body["schema"]["properties"]["rows"]["items"]["properties"]["name"] == {
        "type": "string", "description": "company"}
    assert "fintech CTOs" in body["prompt"] and "never invent" in body["prompt"]
    assert out["columns"] == ["name", "title"]
    assert out["rows"][0]["_sources"] == ["https://acme.test/about"]
    assert any("2 agent credits" in n for n in NOTES)


def test_leads_finisher_is_registered():
    assert fc.JOBS["firecrawl-leads"][0] == "leads"
    assert fc.CAPS["leads"] is fc.firecrawl_leads


def test_caps_keys_are_the_contract_names():
    assert set(fc.CAPS) == {"extract", "parse", "brand", "company", "people", "leads", "monitor",
                            "scholar", "scholar_read", "connector"}


# ---------------------------------------------------------------- parse: json output and cost caps

def test_parse_returns_json_and_link_outputs(monkeypatch, tmp_path, fake_http):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 hello")
    seen = _fake_parse(monkeypatch, {"success": True, "data": {
        "json": {"total": 3}, "links": ["https://a.test"], "images": ["https://a.test/i.png"]}})
    out = fc.firecrawl_parse(str(pdf), make_args(fmt="json", schema={"type": "object"}))
    assert out["json"] == {"total": 3} and out["content"] == ""
    assert out["links"] == ["https://a.test"] and out["images"] == ["https://a.test/i.png"]
    assert _parse_opts(seen["body"])["formats"] == [{"type": "json", "schema": {"type": "object"}}]


def test_parse_defaults_pdf_pages_to_ten(monkeypatch, tmp_path, fake_http):
    NOTES.clear()
    pdf = tmp_path / "long.pdf"
    pdf.write_bytes(b"%PDF-1.4 hello")
    seen = _fake_parse(monkeypatch, {"success": True, "data": {"markdown": "# ok"}})
    fc.firecrawl_parse(str(pdf), make_args())
    assert _parse_opts(seen["body"])["parsers"] == [{"type": "pdf", "maxPages": 10}]
    assert any("defaulting to 10 pages" in n for n in NOTES)


def test_parse_refuses_pages_above_max_cost(monkeypatch, tmp_path, fake_http):
    monkeypatch.setattr(fc, "_credit_rate", lambda: 0.005)
    pdf = tmp_path / "long.pdf"
    pdf.write_bytes(b"%PDF-1.4 hello")
    calls = []
    monkeypatch.setattr(fc, "_send_multipart", lambda *a, **k: calls.append(1) or {})
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_parse(str(pdf), make_args(max_pages=50, max_cost=0.02))
    assert e.value.kind == "unsupported"
    assert "--max-cost $0.02" in e.value.msg
    assert calls == []


def test_parse_caps_pdf_pages_to_max_cost(monkeypatch, tmp_path, fake_http):
    monkeypatch.setattr(fc, "_credit_rate", lambda: 0.005)
    NOTES.clear()
    pdf = tmp_path / "long.pdf"
    pdf.write_bytes(b"%PDF-1.4 hello")
    seen = _fake_parse(monkeypatch, {"success": True, "data": {"markdown": "# ok"}})
    fc.firecrawl_parse(str(pdf), make_args(max_cost=0.02))
    assert _parse_opts(seen["body"])["parsers"] == [{"type": "pdf", "maxPages": 4}]
    assert any("caps /parse at 4 PDF pages" in n for n in NOTES)


def test_parse_pages_flag_still_applies_the_page_cap(monkeypatch, tmp_path, fake_http):
    """--pages (per-page markdown) must not bypass --max-cost: the cap applies to every PDF."""
    monkeypatch.setattr(fc, "_credit_rate", lambda: 0.005)
    NOTES.clear()
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4 hello")
    seen = _fake_parse(monkeypatch, {"success": True, "data": {"markdown": "# ok"}})
    fc.firecrawl_parse(str(pdf), make_args(fmt="markdown", pages=True, max_cost=0.05))
    parsers = _parse_opts(seen["body"])["parsers"]
    assert parsers == [{"type": "pdf", "maxPages": 10, "pages": True}]
    assert any("caps /parse at 10 PDF pages" in n for n in NOTES)


def test_parse_pages_flag_default_cap_without_max_cost(monkeypatch, tmp_path, fake_http):
    NOTES.clear()
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4 hello")
    seen = _fake_parse(monkeypatch, {"success": True, "data": {"markdown": "# ok"}})
    fc.firecrawl_parse(str(pdf), make_args(fmt="markdown", pages=True))
    assert _parse_opts(seen["body"])["parsers"] == [{"type": "pdf", "maxPages": 10, "pages": True}]


# ---------------------------------------------------------------- monitor

def test_monitor_schedule_five_words_is_not_cron():
    assert fc._mon_schedule(make_args(schedule="every day at 9 am")) == {
        "text": "every day at 9 am", "timezone": "UTC"}
    assert fc._mon_schedule(make_args(schedule="every 2 hours on weekdays")) == {
        "text": "every 2 hours on weekdays", "timezone": "UTC"}
    assert fc._mon_schedule(make_args(schedule="0 9 * * 1-5")) == {
        "cron": "0 9 * * 1-5", "timezone": "UTC"}


def test_monitor_target_with_commas_stays_one_url(fake_http):
    url = "https://maps.example.com/@40.7,-74.0,12z"
    fake_http.add("POST", "v2/monitor", {"success": True, "data": {"id": "mon1"}})
    fc.firecrawl_monitor("create", make_args(target=url, schedule="hourly"))
    assert fake_http.calls[0]["body"]["targets"] == [{"type": "scrape", "urls": [url]}]


def test_monitor_rejects_unsafe_ids(fake_http):
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_monitor("delete", make_args(id="abc/../../crawl/xyz"))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_monitor_quotes_id_in_path(fake_http):
    fake_http.add("GET", "v2/monitor/", {"success": True, "data": {"id": "mon:1"}})
    fc.firecrawl_monitor("get", make_args(id="mon:1"))
    assert fake_http.calls[0]["url"] == "https://api.firecrawl.dev/v2/monitor/mon%3A1"


def test_valid_id_trailing_newline_is_rejected(fake_http):
    """fullmatch, not match: match would accept "mon1\\n" because $ matches before a final newline."""
    with pytest.raises(ProviderError) as e:
        fc._valid_id("mon1\n", "monitor id")
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_finish_leads_rejects_unsafe_job_id_before_any_request(fake_http):
    with pytest.raises(ProviderError) as e:
        fc.finish_firecrawl_leads("r1/../../wallet", 0)
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_leads_finisher_honours_zero_max_wait(fake_http):
    """max_wait=0 means "check once, then hand back the job", not "use the default"."""
    fake_http.add("POST", "v2/agent", {"success": True, "id": "ag0"})
    fake_http.add("GET", "v2/agent/ag0", {"success": True, "status": "processing"})
    with pytest.raises(JobPending):
        fc.firecrawl_leads(make_args(query="fintech", num=1, max_cost=0.01, max_wait=0,
                                     columns=[{"name": "name"}]))
    assert len(fake_http.calls) == 2  # POST + exactly one status check


def test_monitor_events_rejects_bad_since_without_a_call(fake_http):
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_monitor("events", make_args(id="mon1", since="not a date"))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_day_bad_date_is_provider_error():
    with pytest.raises(ProviderError) as e:
        fc._day("not a date")
    assert e.value.kind == "unsupported"


# ---------------------------------------------------------------- Alexandria helpers

def test_opt_for_short_hint_does_not_match_substring():
    opts = {"keywords": "string", "work_email": "string"}
    assert fc._opt_for(opts, "limit") == (None, None)
    assert fc._opt_for(opts, "email") == ("work_email", "string")


def test_payload_list_finds_an_unnamed_array():
    assert fc._payload_list({"studies": [{"id": "NCT1"}], "totalCount": 1}) == [{"id": "NCT1"}]


def test_people_discovery_limit_ignores_num(fake_http):
    tool = _alex_tool(options=[{"name": "query", "type": "string"}, {"name": "limit", "type": "integer"}])
    fake_http.add("POST", "v2/search", {"success": True, "data": {"tools": [tool]}})
    fake_http.add("POST", "v2/scrape", _alex_reply({"people": [{"full_name": "A"}, {"full_name": "B"}]}))
    a = make_args(alexandria=True, action="search", query="cto", num=1)
    out = fc.firecrawl_people(a)
    assert fake_http.calls[0]["body"]["limit"] == 10
    assert fake_http.calls[1]["body"]["alexandria"]["options"]["limit"] == 1
    assert len(out["records"]) == 1


def test_connector_discovers_by_source_and_reads_arbitrary_arrays(fake_http):
    fake_http.add("POST", "v2/search", {"success": True, "data": {"tools": [
        _alex_tool(provider="pubmed", capability="papers/search", description="PubMed papers")]}})
    fake_http.add("POST", "v2/scrape", _alex_reply(
        {"studies": [{"pmid": "1", "title": "A"}, {"pmid": "2", "title": "B"}], "totalCount": 2}))
    a = make_args(alexandria=True, source="pubmed", query="crispr", num=1)
    out = fc.firecrawl_connector(a)
    assert fake_http.calls[0]["body"]["query"] == "pubmed"
    assert out["results"] == [{"pmid": "1", "title": "A"}]


def test_brand_needs_a_domain():
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_brand(make_args())
    assert e.value.kind == "unsupported"


# ---------------------------------------------------------------- scholar

def test_paper_links_handles_empty_id_lists():
    assert fc._paper_links({"primaryId": "", "ids": {"arxiv": [], "doi": []}}) == (None, None, None)


def test_scholar_needs_a_query():
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_scholar(make_args(query=None))
    assert e.value.kind == "unsupported"


def test_scholar_maps_sort_aliases(fake_http):
    fake_http.add("GET", "v2/search/research/papers", {"success": True, "results": [{
        "paperId": "1", "primaryId": "arxiv:2105.05233", "ids": {"arxiv": ["2105.05233"]},
        "title": "A paper", "abstract": "a", "authors": ["X"], "createdDate": "2021-05-11"}]})
    fc.firecrawl_scholar(make_args(query="diffusion", num=1, sort="newest"))
    assert fake_http.calls[0]["params"]["sort"] == "date_desc"


# ---------------------------------------------------------------- leads

def test_lead_columns_accept_bare_names_and_json():
    assert fc._lead_columns(make_args(columns=["name"])) == [{"name": "name"}]
    assert fc._lead_columns(make_args(columns="name,email")) == [{"name": "name"}, {"name": "email"}]
    assert fc._lead_columns(make_args(columns='[{"name": "email", "type": "string"}]')) == [
        {"name": "email", "type": "string"}]


def test_leads_needs_a_query():
    a = make_args(query=None, columns=[{"name": "name"}], max_cost=0.01)
    with pytest.raises(ProviderError) as e:
        fc.firecrawl_leads(a)
    assert e.value.kind == "unsupported"


def test_leads_string_columns_and_unrequired_schema(fake_http):
    fake_http.add("POST", "v2/agent", {"success": True, "id": "ag1", "status": "processing"})
    fake_http.add("GET", "v2/agent/ag1", {"success": True, "status": "completed",
                                          "data": {"rows": [{"name": "Acme"}]}})
    a = make_args(query="fintech", num=1, max_cost=0.01, max_wait=10, columns=["name"])
    out = fc.firecrawl_leads(a)
    body = fake_http.calls[0]["body"]
    item = body["schema"]["properties"]["rows"]["items"]
    assert item["properties"]["name"] == {"type": "string"}
    assert "required" not in item
    assert out["columns"] == ["name"]


def test_leads_zero_or_large_max_credits_still_respect_max_cost(fake_http, monkeypatch):
    monkeypatch.setattr(fc, "_credit_rate", lambda: 0.005)
    fake_http.add("POST", "v2/agent", {"success": True, "id": "ag1", "status": "processing"})
    fake_http.add("GET", "v2/agent/ag1", {"success": True, "status": "completed",
                                          "data": {"rows": [{"name": "Acme"}]}})
    for credits in (0, 50):
        a = make_args(query="fintech", num=1, max_credits=credits, max_cost=0.01, max_wait=10,
                      columns=[{"name": "name"}])
        fc.firecrawl_leads(a)
        assert fake_http.calls[-2]["body"]["maxCredits"] == 2
