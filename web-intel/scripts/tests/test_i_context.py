import pytest

from wscore import core
from wscore.testing import make_args

from wintel import i_context


@pytest.fixture(autouse=True)
def _clear_notes():
    core.NOTES.clear()
    yield
    core.NOTES.clear()


def test_caps_names():
    assert set(i_context.CAPS) >= {"extract", "brand", "people", "company", "scholar", "scholar_read", "monitor", "enrich"}


def test_people_search_semantic_request_and_parse(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/search", {
        "results": [{
            "name": "Alex Morgan",
            "description": "Sales leader",
            "profiles": ["https://www.linkedin.com/in/alex/"],
            "location": {"country_code": "US", "region": "California", "city": "San Francisco"},
            "role": {"title": "VP of Sales", "seniority": "executive",
                     "company": {"name": "Solstice", "domain": "solstice.example"}},
            "years_of_experience": 12,
            "skills": ["Sales"],
        }],
        "next_cursor": None,
    })
    a = make_args(query="VPs of sales", filters={"countries": ["US"], "years_of_experience_min": 5}, num=5)
    res = i_context.context_people(a)
    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/v1/people/search")
    assert call["headers"]["Authorization"] == "Bearer test-key"
    assert call["body"] == {"query": "VPs of sales", "filters": {"countries": ["US"], "years_of_experience_min": 5}}
    rec = res["records"][0]
    assert rec["name"] == "Alex Morgan"
    assert rec["title"] == "VP of Sales"
    assert rec["company"] == "Solstice"
    assert rec["domain"] == "solstice.example"
    assert rec["linkedin"] == "https://www.linkedin.com/in/alex/"
    assert rec["location"] == "San Francisco, California, US"
    assert res["mode"] == "people search fast"


def test_people_search_explicit_filters_when_no_query(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/search", {"results": [], "next_cursor": None})
    a = make_args(query=None, filters={"title": "VP Sales", "seniority": "executive",
                                       "company_domain": "stripe.com", "countries": ["US"]})
    with pytest.raises(core.ProviderError) as e:
        i_context.context_people(a)
    assert e.value.kind == "empty"
    assert fake_http.calls[0]["body"] == {
        "type": "explicit", "titles": ["VP Sales"], "seniorities": ["executive"],
        "company_domains": ["stripe.com"], "countries": ["US"],
    }


def test_people_enrich_request_and_parse(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/enrich", {
        "match": {"status": "candidate", "score": 87, "person": {
            "name": {"full": "Jane Example", "first": "Jane", "last": "Example"},
            "email": "jane@example.com",
            "location": {"display": "San Francisco, CA, US"},
            "social_urls": ["https://www.linkedin.com/in/jane/"],
            "website_urls": [],
            "current_role": {"title": "Head of Sales",
                             "organization": {"name": "Example Inc", "domain": "example.com"}},
            "skills": ["Sales"],
        }},
    })
    a = make_args(action="enrich", linkedin_url="https://www.linkedin.com/in/jane/",
                  email="jane@example.com", name="Jane Example")
    res = i_context.context_people(a)
    assert fake_http.calls[0]["body"] == {
        "social_urls": ["https://www.linkedin.com/in/jane/"], "email": "jane@example.com",
        "name": {"first": "Jane", "last": "Example"},
    }
    rec = res["records"][0]
    assert rec["name"] == "Jane Example"
    assert rec["title"] == "Head of Sales"
    assert rec["company"] == "Example Inc"
    assert rec["email"] == "jane@example.com"
    assert rec["sources"] == ["https://www.linkedin.com/in/jane/"]
    assert rec["confidence"] == 0.87


def test_people_enrich_not_found_is_an_empty_error(fake_http):
    """Not finding a candidate must fall through the chain, not end it with an empty success."""
    fake_http.add("POST", "api.context.dev/v1/people/enrich",
                  {"match": {"status": "not_found", "score": None, "person": None}})
    a = make_args(action="enrich", email="jane@example.com")
    with pytest.raises(core.ProviderError) as e:
        i_context.context_people(a)
    assert e.value.kind == "empty"
    assert "no candidate matched" in e.value.msg
    assert any("no candidate matched" in n for n in core.NOTES)


def test_company_search_request_and_parse(fake_http):
    fake_http.add("POST", "api.context.dev/v1/company/search", {
        "results": [{
            "name": "Solstice", "domain": "solstice.example",
            "description": "Solar software",
            "socials": {"linkedin": "https://www.linkedin.com/company/solstice", "x": None},
            "industries": ["Renewable Energy"], "founded_year": 2018,
            "headquarters": {"country_code": "US", "region": "California", "city": "San Francisco"},
            "employees": {"count": None, "min": 51, "max": 200},
            "revenue": {"min_usd": None, "max_usd": None},
            "funding": {"stage": "series_b", "total_usd": 40000000},
        }],
        "next_cursor": None,
    })
    a = make_args(query="robotics companies", filters={"country": "DE", "employees_min": 50}, num=3)
    res = i_context.context_company(a)
    assert fake_http.calls[0]["url"].endswith("/v1/company/search")
    assert fake_http.calls[0]["body"] == {
        "query": "robotics companies",
        "filters": {"countries": ["DE"], "employees_min": 50},
    }
    rec = res["records"][0]
    assert rec["name"] == "Solstice"
    assert rec["industry"] == "Renewable Energy"
    assert rec["hq"] == {"country": "US", "city": "San Francisco", "region": "California"}
    assert rec["employees"] == "51 to 200"
    assert rec["founded"] == 2018
    assert rec["socials"] == {"linkedin": "https://www.linkedin.com/company/solstice"}
    assert rec["sources"] == ["https://solstice.example"]


def test_company_enrich_by_domain_request_and_parse(fake_http):
    fake_http.add("POST", "api.context.dev/v1/brand/retrieve", {
        "status": "ok",
        "brand": {
            "domain": "solstice.example", "title": "Solstice",
            "description": "Solar software", "email": "hi@solstice.example", "phone": "+1 555 0100",
            "address": {"city": "San Francisco", "country_code": "US"},
            "employees": {"count": 120},
            "industries": {"eic": ["Renewable Energy"]},
            "socials": [{"type": "linkedin", "url": "https://www.linkedin.com/company/solstice"}],
            "logos": [{"url": "https://cdn.example/logo.svg"}],
        },
    })
    a = make_args(action="enrich", domain="https://www.solstice.example/pricing")
    res = i_context.context_company(a)
    assert fake_http.calls[0]["body"] == {
        "type": "by_domain", "domain": "solstice.example",
        "timeoutOpts": {"milliseconds": 60000, "behavior": "return-partial"},
    }
    rec = res["records"][0]
    assert rec["name"] == "Solstice"
    assert rec["employees"] == 120
    assert rec["emails"] == ["hi@solstice.example"]
    assert rec["phones"] == ["+1 555 0100"]
    assert rec["industry"] == "Renewable Energy"
    assert rec["socials"] == {"linkedin": "https://www.linkedin.com/company/solstice"}


def test_brand_by_name_optional_field(fake_http):
    fake_http.add("POST", "api.context.dev/v1/brand/retrieve", {"brand": {"domain": "apple.com", "title": "Apple"}})
    a = make_args(name="Apple Inc")
    res = i_context.context_brand(a)
    assert fake_http.calls[0]["body"] == {
        "type": "by_name", "name": "Apple Inc",
        "timeoutOpts": {"milliseconds": 60000, "behavior": "return-partial"},
    }
    assert res["domain"] == "apple.com"


def test_scholar_request_with_dates_and_parse(fake_http):
    fake_http.add("POST", "api.context.dev/v1/scholar/search", {
        "data": [{
            "id": "doi:10.1234/abc", "url": "https://example.org/paper",
            "title": "A paper", "snippet": "matching passage", "published_at": "2024-05-02T00:00:00Z",
            "full_text_url": "https://example.org/paper.pdf", "full_text_format": "pdf",
        }],
        "has_more": False, "next_cursor": None, "meta": {"count": 1},
    })
    a = make_args(query="CRISPR off-target", num=25, sort="date_desc", since="2024-01-01", until="2024-12-31")
    res = i_context.context_scholar(a)
    assert fake_http.calls[0]["body"] == {
        "query": "CRISPR off-target", "limit": 25, "sort": "date_desc",
        "filterBy": {"date": {"from": 1704067200000, "to": 1735689599999}},
    }
    r = res["results"][0]
    assert r["title"] == "A paper"
    assert r["year"] == 2024
    assert r["doi"] == "10.1234/abc"
    assert r["pdf_url"] == "https://example.org/paper.pdf"
    assert r["snippet"] == "matching passage"
    assert res["mode"] == "scholar date_desc"


def test_scholar_read_searches_then_scrapes_full_text(fake_http):
    fake_http.add("POST", "api.context.dev/v1/scholar/search", {
        "data": [{"id": "doi:10.1234/abc", "url": "https://example.org/paper", "title": "A paper",
                  "snippet": "passage", "published_at": None,
                  "full_text_url": "https://example.org/paper.pdf", "full_text_format": "pdf"}],
        "has_more": False, "next_cursor": None, "meta": {"count": 1},
    })
    fake_http.add("POST", "api.context.dev/v1/web/scrape",
                  {"metadata": {"title": "A paper"},
                   "markdown": {"success": True, "data": "full text body"}})
    res = i_context.context_scholar_read("10.1234/abc", make_args())
    assert fake_http.calls[0]["body"] == {"query": "doi:10.1234/abc", "limit": 1}
    assert fake_http.calls[1]["body"] == {
        "url": "https://example.org/paper.pdf", "formats": {"markdown": True},
        "sharedParams": {"mainContentOnly": True},
    }
    assert res == {"title": "A paper", "content": "full text body", "passages": ["passage"]}


def test_monitor_create_page_request_and_parse(fake_http):
    fake_http.add("POST", "api.context.dev/v1/monitors", {
        "id": "mon_1", "mode": "web", "name": "Acme pricing",
        "target": {"type": "page", "url": "https://acme.com/pricing", "instructions": "Report pricing changes"},
        "change_detection": {"type": "semantic"},
        "schedule": {"type": "interval", "frequency": 6, "unit": "hours"},
        "status": "active", "initial_run_id": "run_1",
    })
    a = make_args(target="https://acme.com/pricing", schedule="every 6 hours",
                  goal="Report pricing changes", webhook="https://example.com/hook", name="Acme pricing")
    res = i_context.context_monitor("create", a)
    assert fake_http.calls[0]["body"] == {
        "name": "Acme pricing",
        "target": {"type": "page", "url": "https://acme.com/pricing", "instructions": "Report pricing changes"},
        "change_detection": {"type": "semantic"},
        "schedule": {"type": "interval", "frequency": 6, "unit": "hours"},
        "webhook": {"url": "https://example.com/hook"},
    }
    assert res["id"] == "mon_1" and res["status"] == "active" and res["events"] == []


def test_monitor_list_get_delete_run_events(fake_http):
    fake_http.add("GET", "api.context.dev/v1/monitors", {"data": [{"id": "mon_1", "status": "active",
                                                                   "target": {"type": "page"},
                                                                   "schedule": {"type": "interval"}}],
                                                          "has_more": False, "next_cursor": None}, once=True)
    rows = i_context.context_monitor("list", make_args(query="pricing", status="active", num=50))
    assert fake_http.calls[0]["params"] == {"q": "pricing", "status": "active", "limit": 50}
    assert rows[0]["id"] == "mon_1"

    fake_http.add("GET", "api.context.dev/v1/monitors/mon_1", {"id": "mon_1", "status": "active"}, once=True)
    assert i_context.context_monitor("get", make_args(id="mon_1"))["id"] == "mon_1"

    fake_http.add("DELETE", "api.context.dev/v1/monitors/mon_1", {"id": "mon_1", "deleted": True}, once=True)
    assert i_context.context_monitor("delete", make_args(id="mon_1"))["status"] == "deleted"

    fake_http.add("POST", "api.context.dev/v1/monitors/mon_1/run",
                  {"monitor_id": "mon_1", "run_id": "run_2", "queued": True})
    run = i_context.context_monitor("run", make_args(id="mon_1"))
    assert run["status"] == "queued" and run["run_id"] == "run_2"

    fake_http.add("GET", "api.context.dev/v1/monitors/mon_1/changes", {
        "data": [{"id": "chg_1", "title": "Changed", "summary": "Pricing changed",
                  "url": "https://acme.com/pricing", "detected_at": "2026-12-01T00:00:00Z",
                  "diff": "-1 +2", "confidence": 0.9}],
        "has_more": False, "next_cursor": None,
    })
    ev = i_context.context_monitor("events", make_args(id="mon_1", since="7d"))
    assert ev["id"] == "mon_1"
    assert ev["events"][0]["title"] == "Changed"
    assert fake_http.calls[-1]["params"]["since"].endswith("Z")


def test_monitor_list_reads_the_limit_flag(fake_http):
    """`wi monitor list` defines --limit, not --num."""
    fake_http.add("GET", "api.context.dev/v1/monitors", {"data": []}, once=True)
    i_context.context_monitor("list", make_args(limit=5, num=8))
    assert fake_http.calls[0]["params"]["limit"] == 5


def test_monitor_events_reads_the_limit_flag(fake_http):
    fake_http.add("GET", "api.context.dev/v1/monitors/mon_1/changes", {"data": []}, once=True)
    i_context.context_monitor("events", make_args(id="mon_1", limit=5, num=8))
    assert fake_http.calls[0]["params"]["limit"] == 5


def test_monitor_unsupported_action_and_cron(fake_http):
    with pytest.raises(core.ProviderError) as e:
        i_context.context_monitor("pause", make_args(id="mon_1"))
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError) as e2:
        i_context.context_monitor("create", make_args(target="https://acme.com", schedule="0 6 * * *"))
    assert e2.value.kind == "unsupported"


def test_extract_prompt_only_uses_permissive_schema(fake_http):
    fake_http.add("POST", "api.context.dev/v1/web/scrape",
                  {"json": {"success": True, "data": {"title": "X"}}})
    res = i_context.context_extract("https://example.com", make_args(prompt="Find the title"))
    assert fake_http.calls[0]["body"] == {
        "url": "https://example.com", "formats": {"json": True},
        "jsonParams": {"schema": {"type": "object", "additionalProperties": True},
                       "instructions": "Find the title"},
    }
    assert res == {"title": "X"}
    assert i_context.JSON_CREDIT_NOTE in core.NOTES


def test_extract_with_schema_keeps_existing_request(fake_http):
    schema = {"type": "object", "properties": {"title": {"type": "string"}}}
    fake_http.add("POST", "api.context.dev/v1/web/scrape",
                  {"json": {"success": True, "data": {"title": "X"}, "isTruncated": True}})
    i_context.context_extract("https://example.com", make_args(schema=schema, prompt="only facts"))
    assert fake_http.calls[0]["body"] == {
        "url": "https://example.com", "formats": {"json": True},
        "jsonParams": {"schema": schema, "instructions": "only facts"},
    }
    assert any("truncated" in n for n in core.NOTES)


def test_enrich_company_row_fills_columns(fake_http):
    fake_http.add("POST", "api.context.dev/v1/brand/retrieve", {"brand": {
        "domain": "acme.com", "title": "Acme", "description": "Widgets",
        "address": {"city": "Austin", "country_code": "US"},
        "employees": {"min": 11, "max": 50}, "industries": {"eic": ["Machinery"]},
        "email": "hi@acme.com",
    }})
    columns = [{"name": "company_name"}, {"name": "industry"}, {"name": "employees"},
               {"name": "company_domain"}, {"name": "hq_country"}, {"name": "missing_field"}]
    out = i_context.context_enrich({"domain": "acme.com"}, columns, make_args())
    assert fake_http.calls[0]["body"]["type"] == "by_domain"
    assert out["company_name"] == "Acme"
    assert out["industry"] == "Machinery"
    assert out["employees"] == "11 to 50"
    assert out["company_domain"] == "acme.com"
    assert out["hq_country"] == "US"
    assert out["missing_field"] is None
    assert out["_sources"] == ["https://acme.com"]
    assert "_confidence" not in out


def test_enrich_person_row_uses_people_enrich(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/enrich", {"match": {
        "status": "candidate", "score": 75, "person": {
            "name": {"full": "Jane Example"}, "email": "jane@example.com",
            "current_role": {"title": "CTO", "organization": {"name": "Example", "domain": "example.com"}},
            "social_urls": ["https://www.linkedin.com/in/jane/"], "website_urls": [],
        }}})
    out = i_context.context_enrich(
        {"linkedin": "https://www.linkedin.com/in/jane/"},
        [{"name": "name"}, {"name": "title"}, {"name": "email"}], make_args())
    assert fake_http.calls[0]["body"] == {"social_urls": ["https://www.linkedin.com/in/jane/"]}
    assert out == {"name": "Jane Example", "title": "CTO", "email": "jane@example.com",
                   "_sources": ["https://www.linkedin.com/in/jane/"], "_confidence": 0.75}


def test_enrich_without_clues_is_unsupported(fake_http):
    with pytest.raises(core.ProviderError) as e:
        i_context.context_enrich({"notes": "nothing"}, [{"name": "name"}], make_args())
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_people_enrich_normalizes_domain_url(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/enrich",
                  {"match": {"status": "not_found", "score": None, "person": None}})
    with pytest.raises(core.ProviderError):
        i_context.context_people(make_args(action="enrich", name="Jane Doe",
                                           domain="https://www.acme.com/about"))
    assert fake_http.calls[0]["body"]["company"]["domain"] == "acme.com"


def test_people_explicit_ignores_deep(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/search", {"results": []})
    a = make_args(query=None, filters={"title": "VP Sales"}, deep=True)
    with pytest.raises(core.ProviderError) as e:
        i_context.context_people(a)
    assert e.value.kind == "empty"
    assert fake_http.calls[0]["body"] == {"type": "explicit", "titles": ["VP Sales"]}
    assert any("--deep is ignored" in n for n in core.NOTES)
    assert any("10 credits" in n for n in core.NOTES)
    assert not any("50 credits" in n for n in core.NOTES)


def test_people_no_query_fallback_normalizes_semantic_filters(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/search", {"results": []})
    a = make_args(query=None, filters={"company": "Stripe", "countries": "US",
                                       "years_of_experience_min": "5"})
    with pytest.raises(core.ProviderError) as e:
        i_context.context_people(a)
    assert e.value.kind == "empty"
    assert fake_http.calls[0]["body"] == {
        "query": "Stripe US 5", "filters": {"countries": ["US"], "years_of_experience_min": 5},
    }


def test_people_filters_as_json_string(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/search", {"results": []})
    a = make_args(query="VPs of sales", filters='{"countries": "US,DE", "years_of_experience_min": "5"}')
    with pytest.raises(core.ProviderError) as e:
        i_context.context_people(a)
    assert e.value.kind == "empty"
    assert fake_http.calls[0]["body"]["filters"] == {"countries": ["US", "DE"], "years_of_experience_min": 5}


def test_people_bad_experience_filter_is_unsupported(fake_http):
    a = make_args(query="VPs of sales", filters={"years_of_experience_min": "five"})
    with pytest.raises(core.ProviderError) as e:
        i_context.context_people(a)
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_scholar_read_url_uses_metadata_title(fake_http):
    fake_http.add("POST", "api.context.dev/v1/web/scrape",
                  {"metadata": {"title": "Doc Title"},
                   "markdown": {"success": True, "data": "page body"}})
    res = i_context.context_scholar_read("https://example.org/page", make_args())
    assert res == {"title": "Doc Title", "content": "page body"}


def test_scholar_read_blocked_page_is_blocked(fake_http):
    fake_http.add("POST", "api.context.dev/v1/web/scrape",
                  {"markdown": {"success": False, "error_code": "WEBSITE_BLOCKED", "message": "bot wall"}})
    with pytest.raises(core.ProviderError) as e:
        i_context.context_scholar_read("https://example.org/page", make_args())
    assert e.value.kind == "blocked"


def test_scholar_since_epoch_zero_is_kept(fake_http):
    fake_http.add("POST", "api.context.dev/v1/scholar/search",
                  {"data": [{"title": "Old paper"}], "meta": {"count": 1}})
    i_context.context_scholar(make_args(query="old", since="1970-01-01", until=None))
    assert fake_http.calls[0]["body"]["filterBy"] == {"date": {"from": 0}}


def test_scholar_bad_date_is_unsupported(fake_http):
    with pytest.raises(core.ProviderError) as e:
        i_context.context_scholar(make_args(query="x", since="not-a-date"))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_monitor_bad_id_is_rejected(fake_http):
    with pytest.raises(core.ProviderError) as e:
        i_context.context_monitor("get", make_args(id="mon_1/run"))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_enrich_company_email_is_not_used_when_company_name_is_known(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/enrich",
                  {"match": {"status": "not_found", "score": None, "person": None}})
    fake_http.add("POST", "api.context.dev/v1/brand/retrieve", {"brand": {"title": "Acme"}})
    out = i_context.context_enrich({"email": "jane@gmail.com", "company": "Acme"},
                                   [{"name": "company_name"}], make_args())
    brand = next(c for c in fake_http.calls if "brand/retrieve" in c["url"])
    assert brand["body"]["type"] == "by_name"
    assert brand["body"]["name"] == "Acme"
    assert "email" not in brand["body"]
    assert out["company_name"] == "Acme"


def test_enrich_company_looking_name_does_not_call_people(fake_http):
    fake_http.add("POST", "api.context.dev/v1/brand/retrieve",
                  {"brand": {"domain": "acme.com", "title": "Acme"}})
    out = i_context.context_enrich({"name": "Acme Corp", "domain": "acme.com"},
                                   [{"name": "name"}], make_args())
    assert all("people/enrich" not in c["url"] for c in fake_http.calls)
    assert fake_http.calls[0]["body"]["type"] == "by_domain"
    assert out["name"] == "Acme"


def test_enrich_bare_company_name_uses_brand_by_name(fake_http):
    fake_http.add("POST", "api.context.dev/v1/brand/retrieve", {"brand": {"title": "Acme"}})
    out = i_context.context_enrich({"name": "Acme"}, [{"name": "company_name"}], make_args())
    assert fake_http.calls[0]["body"]["type"] == "by_name"
    assert fake_http.calls[0]["body"]["name"] == "Acme"
    assert out["company_name"] == "Acme"


def test_enrich_two_token_name_is_still_a_person(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/enrich", {"match": {
        "status": "candidate", "score": 50, "person": {"name": {"full": "Jane Doe"}}}})
    out = i_context.context_enrich({"name": "Jane Doe"}, [{"name": "name"}], make_args())
    assert fake_http.calls[0]["url"].endswith("/v1/people/enrich")
    assert out["name"] == "Jane Doe"


def test_enrich_columns_as_string(fake_http):
    fake_http.add("POST", "api.context.dev/v1/brand/retrieve",
                  {"brand": {"domain": "acme.com", "title": "Acme", "industries": {"eic": ["Machinery"]}}})
    out = i_context.context_enrich({"domain": "acme.com"}, "company_name,industry", make_args())
    assert out["company_name"] == "Acme"
    assert out["industry"] == "Machinery"
