import datetime as dt

import pytest

from wscore import core, p_context
from wscore.testing import make_args


def test_search_default_request_is_unchanged(fake_http):
    fake_http.add("POST", "api.context.dev/v1/web/search",
                  {"results": [{"title": "A", "url": "https://a.com/x", "description": "d"}]})
    res = p_context.context_search(make_args(query="x", num=2, content="none"))
    assert fake_http.calls[0]["body"] == {"query": "x", "numResults": 2}
    assert res["results"][0]["url"] == "https://a.com/x"


def test_search_reports_credits_from_key_metadata(fake_http):
    fake_http.add("POST", "api.context.dev/v1/web/search",
                  {"results": [{"title": "A", "url": "https://a.com", "description": "d"}],
                   "key_metadata": {"credits_consumed": 1, "credits_remaining": 10}})
    res = p_context.context_search(make_args(query="x", content="none"))
    assert res["mode"] == "none · 1 credit"


def test_fetch_default_request_is_unchanged(fake_http):
    fake_http.add("POST", "api.context.dev/v1/web/scrape",
                  {"url": "https://a.com", "markdown": {"success": True, "data": "hello"},
                   "metadata": {"title": "T"}})
    res = p_context.context_fetch("https://a.com", make_args())
    assert fake_http.calls[0]["body"] == {
        "url": "https://a.com", "formats": {"markdown": True},
        "sharedParams": {"mainContentOnly": True}}
    assert res["content"] == "hello"


def test_fetch_quality_options_build_exact_body(fake_http):
    fake_http.add("POST", "api.context.dev/v1/web/scrape",
                  {"url": "https://a.com", "markdown": {"success": True, "data": "hello"}})
    a = make_args(network=["https://a.com/api/*"], partial=True, timeout=30,
                  proxy="http://u:p@proxy.example.net:8080", include_frames=False,
                  include_selectors=["article"], exclude_selectors=[".ad"],
                  country="de", ocr=True, page_markers=True, profile="prof1",
                  dismiss_popups=True, scroll=2)
    p_context.context_fetch("https://a.com", a)
    body = fake_http.calls[0]["body"]
    assert body["formats"] == {"markdown": True, "network": True}
    assert body["networkParams"] == {"urls": ["https://a.com/api/*"]}
    assert body["timeoutOpts"] == {"milliseconds": 30000, "behavior": "return-partial"}
    assert body["sharedParams"] == {
        "mainContentOnly": True,
        "includeSelectors": ["article"],
        "excludeSelectors": [".ad"],
        "includeFrames": False,
        "country": "DE",
        "customProxy": {"host": "proxy.example.net", "port": 8080, "username": "u", "password": "p"},
        "profile": "prof1",
        "dismissPopups": True,
        "parsers": {"pdf": {"ocr": "auto", "includeNumberedPages": True}},
        "actions": [{"type": "scroll", "direction": "down", "amount": "viewport", "maxScrolls": 2}],
    }
    assert fake_http.calls[0]["timeout"] == 60


def test_fetch_network_capture_returns_data_when_markdown_empty(fake_http):
    fake_http.add("POST", "api.context.dev/v1/web/scrape",
                  {"url": "https://a.com", "markdown": {"success": False, "data": None},
                   "network": {"requested": True, "success": True,
                               "data": [{"url": "https://a.com/api/q?page=1", "status": 200,
                                         "body": "{\"x\":1}", "encoding": "utf8"}]}})
    res = p_context.context_fetch("https://a.com", make_args(network=["https://a.com/api/*"]))
    assert res["content"] == ""
    assert res["network"][0]["body"] == '{"x":1}'


def test_fetch_surfaces_cache_age_and_credit_cost(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.context.dev/v1/web/scrape",
                  {"url": "https://a.com", "markdown": {"success": True, "data": "hello page"},
                   "cache_metadata": {"status": "hit", "age_ms": 3 * 86_400_000},
                   "key_metadata": {"credits_consumed": 1, "credits_remaining": 99}})
    res = p_context.context_fetch("https://a.com", make_args())
    assert res["mode"] == "markdown · 1 credit"
    assert res["cache_metadata"]["age_ms"] == 3 * 86_400_000
    assert "page served from cache, 3 days old" in core.NOTES


def test_scholar_search_uses_date_filters_and_papers_endpoint(fake_http):
    fake_http.add("POST", "api.context.dev/v1/scholar/search",
                  {"data": [{"id": "p1", "url": "https://arxiv.org/abs/1", "title": "P",
                             "snippet": "passage", "published_at": "2024-03-02T00:00:00Z",
                             "full_text_url": "https://arxiv.org/pdf/1", "full_text_format": "pdf"}]})
    since = dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc)
    until = dt.datetime(2024, 6, 1, tzinfo=dt.timezone.utc)
    res = p_context.context_search(make_args(query="q", num=5, type="papers", since=since, until=until))
    body = fake_http.calls[0]["body"]
    assert body == {"query": "q", "limit": 5,
                    "filterBy": {"date": {"from": int(since.timestamp() * 1000),
                                          "to": int(until.timestamp() * 1000)}}}
    assert res["results"][0]["extra"] == "https://arxiv.org/pdf/1"
    assert res["results"][0]["date"] == "2024-03-02"
    assert res["mode"] == "scholar"


def test_people_search_semantic_shape(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/search",
                  {"results": [{"name": "Alex", "profiles": ["https://li/a"],
                                "location": {"city": "San Francisco", "region": "California", "country_code": "US"},
                                "role": {"title": "VP Sales", "company": {"name": "Solstice", "domain": "solstice.example"}},
                                "years_of_experience": 12}], "next_cursor": None})
    res = p_context.context_search(make_args(query="vps", type="people", num=5))
    assert fake_http.calls[0]["body"] == {"query": "vps", "mode": "fast"}
    row = res["results"][0]
    assert row["url"] == "https://li/a"
    assert "VP Sales at Solstice" in row["snippet"] and "San Francisco" in row["snippet"]


def test_people_search_explicit_filters(fake_http):
    fake_http.add("POST", "api.context.dev/v1/people/search", {"results": [{"name": "A", "profiles": []}]})
    a = make_args(query="", type="people", titles=["vp sales"], countries=["US"], years_min=5)
    res = p_context.context_search(a)
    assert fake_http.calls[0]["body"] == {"type": "explicit", "titles": ["vp sales"],
                                          "countries": ["US"], "years_of_experience_min": 5}
    assert res["mode"] == "explicit"


def test_company_search_shape(fake_http):
    fake_http.add("POST", "api.context.dev/v1/company/search",
                  {"results": [{"name": "Solstice", "domain": "solstice.example",
                                "description": "Solar software", "industries": ["Renewable Energy"],
                                "founded_year": 2018,
                                "headquarters": {"city": "San Francisco", "region": "California", "country_code": "US"},
                                "employees": {"count": None, "min": 51, "max": 200},
                                "funding": {"stage": "series_b"}}], "next_cursor": None})
    res = p_context.context_search(make_args(query="robotics", type="company", employees_min=50))
    assert fake_http.calls[0]["body"] == {"query": "robotics", "mode": "fast",
                                          "filters": {"employees_min": 50}}
    row = res["results"][0]
    assert row["url"] == "https://solstice.example"
    assert "HQ San Francisco" in row["snippet"] and "51-200 employees" in row["snippet"]


def test_research_defaults_to_fast_mode(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.context.dev/v1/web/answers",
                  {"json_content": {"report": "r", "key_findings": []}})
    res = p_context.context_research(make_args(query="q"))
    body = fake_http.calls[0]["body"]
    assert body["mode"] == "fast"
    assert body["task"] == "q"
    assert "context research: fast mode costs 10 credits" in core.NOTES
    assert res["structured"] == {"report": "r", "key_findings": []}


def test_research_uses_ultra_only_for_an_explicit_high_effort(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.context.dev/v1/web/answers", {"json_content": {"report": "r"}})
    p_context.context_research(make_args(query="q", effort="high"))
    assert fake_http.calls[0]["body"]["mode"] == "ultra"
    assert "context research: ultra mode costs 100 credits" in core.NOTES


def test_research_refuses_ultra_below_the_stated_budget(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_context.context_research(make_args(query="q", effort="high", budget_usd=0.1))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_keyless_search_hits_s_context_dev_without_auth(fake_http):
    fake_http.add("GET", "s.context.dev",
                  {"data": [{"title": "T", "url": "https://x", "description": "D"}]})
    res = p_context.context_keyless_search(make_args(query="latest next.js", num=20))
    call = fake_http.calls[0]
    assert call["url"] == "https://s.context.dev/latest+next.js"
    assert call["params"] == {"num": 10}
    assert "Authorization" not in call["headers"]
    assert res == {"results": [{"title": "T", "url": "https://x", "date": "", "extra": "",
                                "snippet": "D"}], "mode": "keyless"}


def test_keyless_search_is_web_only(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_context.context_keyless_search(make_args(query="x", type="people"))
    assert e.value.kind == "unsupported"


@pytest.mark.parametrize("kw, name", [
    ({"since": dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc)}, "since"),
    ({"exclude": ["spam.com"]}, "exclude"),
    ({"country": "de"}, "country"),
    ({"as_of": dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc)}, "as_of"),
])
def test_keyless_search_refuses_filters_it_cannot_honour(fake_http, kw, name):
    with pytest.raises(core.ProviderError) as e:
        p_context.context_keyless_search(make_args(query="x", **kw))
    assert e.value.kind == "unsupported"
    assert name in e.value.msg
    assert fake_http.calls == []


def test_keyless_search_refuses_text_content(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_context.context_keyless_search(make_args(query="x", content="text"))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_keyless_search_notes_the_result_cap(fake_http):
    core.NOTES.clear()
    fake_http.add("GET", "s.context.dev", {"data": [{"title": "T", "url": "https://x", "description": "D"}]})
    p_context.context_keyless_search(make_args(query="x", num=20))
    assert fake_http.calls[0]["params"] == {"num": 10}
    assert "context keyless search returns at most 10 results" in core.NOTES


def test_keyless_fetch_hits_r_context_dev_without_auth(fake_http):
    fake_http.add("GET", "r.context.dev",
                  {"code": 200, "status": 20000,
                   "data": {"title": "T", "url": "https://a.com", "content": "hello world"}})
    res = p_context.context_keyless_fetch("https://a.com", make_args(timeout=20))
    call = fake_http.calls[0]
    assert call["url"] == "https://r.context.dev/https://a.com"
    assert "Authorization" not in call["headers"]
    assert call["headers"]["X-Return-Format"] == "markdown"
    assert call["headers"]["X-Timeout"] == "20"
    assert res["content"] == "hello world"


@pytest.mark.parametrize("url, expected", [
    ("https://es.wikipedia.org/wiki/Canción", "https://r.context.dev/https://es.wikipedia.org/wiki/Canci%C3%B3n"),
    ("https://a.com/a b?q=1", "https://r.context.dev/https://a.com/a%20b?q=1"),
])
def test_keyless_fetch_percent_encodes_the_target_url(fake_http, url, expected):
    fake_http.add("GET", "r.context.dev", {"data": {"url": url, "content": "hello"}})
    p_context.context_keyless_fetch(url, make_args(timeout=20))
    assert fake_http.calls[0]["url"] == expected


@pytest.mark.parametrize("kw, name", [
    ({"question": "why"}, "question"),
    ({"fresh": True}, "fresh"),
    ({"full_page": True}, "full_page"),
    ({"wait": 500}, "wait"),
    ({"partial": True}, "partial"),
    ({"network": ["https://a.com/api/*"]}, "network"),
    ({"country": "de"}, "country"),
    ({"ocr": True}, "ocr"),
    ({"page_markers": True}, "page_markers"),
    ({"proxy": "proxy.example.net:8080"}, "proxy"),
    ({"profile": "prof1"}, "profile"),
    ({"dismiss_popups": True}, "dismiss_popups"),
    ({"scroll": 2}, "scroll"),
    ({"include_frames": True}, "include_frames"),
])
def test_keyless_fetch_refuses_options_it_cannot_honour(fake_http, kw, name):
    with pytest.raises(core.ProviderError) as e:
        p_context.context_keyless_fetch("https://a.com", make_args(**kw))
    assert e.value.kind == "unsupported"
    assert name in e.value.msg
    assert fake_http.calls == []


def test_usage_reads_org_usage(fake_http):
    fake_http.add("GET", "org/usage",
                  {"credits_remaining": 5000,
                   "period": {"start": "2026-01-01T00:00:00Z", "credits_used": 1000},
                   "next_refill": {"at": "2026-02-01T00:00:00Z", "credits": 10000},
                   "auto_topup": {"enabled": False, "credits_used_this_period": 0, "monthly_budget_credits": None},
                   "plan": {"name": "Free", "concurrent_requests": 2, "requests_per_minute": None}})
    lines = p_context.usage()
    assert fake_http.calls[0]["url"].endswith("/v1/org/usage")
    assert lines[0] == "plan: Free · 2 concurrent"
    assert "5,000 remaining" in lines[1]
    assert lines[2].startswith("next refill: 10000 credits at")


def test_usage_returns_empty_when_unsupported(fake_http):
    fake_http.add("GET", "org/usage", core.ProviderError("auth", "nope"))
    assert p_context.usage() == []


def test_keyless_table_covers_search_and_fetch():
    assert set(p_context.KEYLESS) == {"search", "fetch", "price"}
    assert set(p_context.CAPS) >= {"search", "fetch", "answer", "map", "crawl", "research", "price"}


def test_registry_exposes_context_keyless_adapters():
    from wscore import registry
    assert registry.KEYLESS_OPS["search"]["context"] is p_context.context_keyless_search
    assert registry.KEYLESS_OPS["fetch"]["context"] is p_context.context_keyless_fetch
    assert registry.KEYLESS_OPS["price"]["context"] is p_context.context_price
    assert registry.OPS["price"]["context"] is p_context.context_price
    assert registry.USAGE["context"] is p_context.usage


def _no_context_key(monkeypatch):
    monkeypatch.setitem(core.ENV, "CONTEXT_DEV_API_KEY", "")
    monkeypatch.delenv("CONTEXT_DEV_API_KEY", raising=False)


PRICE_RESPONSE = {
    "code": 200, "status": 20000,
    "data": {
        "url": "https://www.context.dev/pricing", "title": "Context.dev", "verdict": "uniform",
        "headline": {"plan": "Starter", "period": "month",
                     "prices": {"us": {"amount": 30, "currency": "USD", "formatted": "$30/mo", "usd": 30}}},
        "plans": [{"plan": "Starter", "period": "month", "spreadRatio": 1, "cheapestCountry": "us",
                   "highestCountry": "gb",
                   "prices": {"us": {"amount": 30, "currency": "USD", "formatted": "$30/mo", "usd": 30},
                              "gb": {"amount": 30, "currency": "USD", "formatted": "$30/mo", "usd": 30}}}],
        "countries": [{"country": "us", "countryName": "United States", "status": "priced"}],
        "fxNote": "Approximate USD conversions using ExchangeRate-API rates from 19 Dec 2026.",
    },
}


def test_price_keyless_default_without_key_has_no_auth(fake_http, monkeypatch):
    core.NOTES.clear()
    _no_context_key(monkeypatch)
    fake_http.add("GET", "price.context.dev", PRICE_RESPONSE)
    res = p_context.context_price(make_args(url="https://www.context.dev/pricing"))
    call = fake_http.calls[0]
    assert call["url"] == "https://price.context.dev/"
    assert call["params"] == {"url": "https://www.context.dev/pricing", "format": "json"}
    assert "Authorization" not in call["headers"]
    assert "X-Countries" not in call["headers"]
    assert "X-No-Cache" not in call["headers"]
    assert res["mode"] == "uniform"
    row = res["results"][0]
    assert row["title"] == "Starter"
    assert row["url"] == "https://www.context.dev/pricing"
    assert row["price"] == 30 and row["currency"] == "USD"
    assert row["snippet"] == "GB: $30/mo (USD 30.00) · US: $30/mo (USD 30.00)"
    assert any("48 h" in n and "approximate" in n for n in core.NOTES)


def test_price_sorts_plans_and_countries_cheapest_first_without_sending_key(fake_http):
    data = {
        "code": 200, "status": 20000,
        "data": {
            "url": "https://www.context.dev/pricing", "verdict": "geo_priced",
            "plans": [
                {"plan": "Pro", "period": "month", "spreadRatio": 5, "cheapestCountry": "jp",
                 "prices": {"us": {"amount": 30, "currency": "USD", "formatted": "$30/mo", "usd": 30},
                            "jp": {"amount": 900, "currency": "JPY", "formatted": "¥900/mo", "usd": 6}}},
                {"plan": "Basic", "period": "month", "spreadRatio": 1.11, "cheapestCountry": "gb",
                 "prices": {"us": {"amount": 5, "currency": "USD", "formatted": "$5/mo", "usd": 5},
                            "gb": {"amount": 4, "currency": "GBP", "formatted": "£4/mo", "usd": 4.5}}},
            ],
        },
    }
    fake_http.add("GET", "price.context.dev", data)
    res = p_context.context_price(make_args(url="https://www.context.dev/pricing",
                                             countries=["US", "gb", "jp"]))
    call = fake_http.calls[0]
    assert call["headers"]["X-Countries"] == "us,gb,jp"
    assert "Authorization" not in call["headers"]  # 14 or fewer countries stay keyless even with a key set
    assert [r["title"] for r in res["results"]] == ["Basic", "Pro"]
    basic, pro = res["results"]
    assert basic["snippet"] == "GB: £4/mo (USD 4.50) · US: $5/mo (USD 5.00)"
    assert (basic["price"], basic["currency"]) == (4, "GBP")
    assert "cheapest gb" in basic["extra"]
    assert pro["snippet"] == "JP: ¥900/mo (USD 6.00) · US: $30/mo (USD 30.00)"
    assert (pro["price"], pro["currency"]) == (900, "JPY")
    assert res["mode"] == "geo_priced"


def test_price_over_14_countries_needs_a_key(fake_http, monkeypatch):
    _no_context_key(monkeypatch)
    countries = ["us", "gb", "de", "fr", "it", "es", "nl", "be", "at", "ch", "se", "no", "dk", "fi", "pl"]
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://www.context.dev/pricing", countries=countries))
    assert e.value.kind == "nokey"
    assert "15 countries" in e.value.msg
    assert fake_http.calls == []


def test_price_over_14_countries_with_key_sends_auth(fake_http):
    countries = ["us", "gb", "de", "fr", "it", "es", "nl", "be", "at", "ch", "se", "no", "dk", "fi", "pl"]
    fake_http.add("GET", "price.context.dev", PRICE_RESPONSE)
    p_context.context_price(make_args(url="https://www.context.dev/pricing", countries=countries))
    call = fake_http.calls[0]
    assert call["headers"]["X-Countries"] == ",".join(countries)
    assert call["headers"]["Authorization"] == "Bearer test-key"


def test_price_14_countries_stays_keyless(fake_http):
    countries = ["us", "gb", "de", "fr", "it", "es", "nl", "be", "at", "ch", "se", "no", "dk", "fi"]
    fake_http.add("GET", "price.context.dev", PRICE_RESPONSE)
    p_context.context_price(make_args(url="https://www.context.dev/pricing", countries=countries))
    call = fake_http.calls[0]
    assert call["headers"]["X-Countries"] == ",".join(countries)
    assert "Authorization" not in call["headers"]


def test_price_fresh_without_key_is_refused(fake_http, monkeypatch):
    _no_context_key(monkeypatch)
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://www.context.dev/pricing", fresh=True))
    assert e.value.kind == "nokey"
    assert fake_http.calls == []


def test_price_fresh_with_key_sends_no_cache_and_auth(fake_http):
    fake_http.add("GET", "price.context.dev", PRICE_RESPONSE)
    p_context.context_price(make_args(url="https://www.context.dev/pricing", fresh=True))
    call = fake_http.calls[0]
    assert call["headers"]["X-No-Cache"] == "true"
    assert call["headers"]["Authorization"] == "Bearer test-key"


def test_price_insufficient_data_is_empty(fake_http):
    fake_http.add("GET", "price.context.dev", {
        "code": 200, "status": 20000,
        "data": {"url": "https://example.com/", "verdict": "insufficient_data", "headline": None,
                 "plans": [], "countries": [{"country": "us", "status": "unavailable",
                                             "reason": "no_price_found"}]}})
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://example.com/", countries=["us"]))
    assert e.value.kind == "empty"


def test_price_no_plans_is_empty(fake_http):
    fake_http.add("GET", "price.context.dev", {
        "code": 200, "status": 20000,
        "data": {"url": "https://www.context.dev/pricing", "verdict": "uniform", "plans": []}})
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://www.context.dev/pricing"))
    assert e.value.kind == "empty"


def test_price_http_error_propagates(fake_http):
    fake_http.add("GET", "price.context.dev", core.ProviderError("http", "HTTP 500: upstream failed", 500))
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://www.context.dev/pricing"))
    assert e.value.kind == "http"
    assert e.value.status == 500
    assert "upstream failed" in e.value.msg


def test_price_key_problem_is_reported_as_auth(fake_http):
    fake_http.add("GET", "price.context.dev",
                  core.ProviderError("auth", "NOT_FOUND | API key not found", 401))
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://www.context.dev/pricing", fresh=True))
    assert e.value.kind == "auth"
    assert e.value.status == 401


@pytest.mark.parametrize("url", [
    "ftp://example.com/pricing",
    "file:///etc/passwd",
    "http://localhost/pricing",
    "http://127.0.0.1/pricing",
    "http://[::1]/pricing",
    "http://user:pass@example.com/pricing",
    "javascript:alert(1)",
    "",
])
def test_price_rejects_non_public_http_urls(fake_http, url):
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url=url))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


@pytest.mark.parametrize("countries", [["usa"], ["u"], ["us", "12"], "all"])
def test_price_rejects_invalid_country_codes(fake_http, countries):
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://www.context.dev/pricing", countries=countries))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_price_paused_context_key_is_exhausted_without_a_request(fake_http):
    core.mark_exhausted("context", "out of credits")
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://www.context.dev/pricing", fresh=True))
    assert e.value.kind == "exhausted"
    assert fake_http.calls == []


def test_price_paused_context_key_over_14_countries_makes_no_request(fake_http):
    core.mark_exhausted("context", "out of credits")
    countries = ["us", "gb", "de", "fr", "it", "es", "nl", "be", "at", "ch", "se", "no", "dk", "fi", "pl"]
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://www.context.dev/pricing", countries=countries))
    assert e.value.kind == "exhausted"
    assert fake_http.calls == []


def test_price_keyed_call_notes_undocumented_credits(fake_http):
    core.NOTES.clear()
    fake_http.add("GET", "price.context.dev", PRICE_RESPONSE)
    p_context.context_price(make_args(url="https://www.context.dev/pricing", fresh=True))
    assert any("not documented" in n and "credit" in n.lower() for n in core.NOTES)


def test_price_keyless_call_adds_no_undocumented_credit_note(fake_http):
    core.NOTES.clear()
    fake_http.add("GET", "price.context.dev", PRICE_RESPONSE)
    p_context.context_price(make_args(url="https://www.context.dev/pricing"))
    assert not any("not documented" in n for n in core.NOTES)


def test_price_rejects_bool_nan_and_infinite_usd(fake_http):
    fake_http.add("GET", "price.context.dev", {
        "code": 200, "status": 20000,
        "data": {
            "url": "https://www.context.dev/pricing", "verdict": "uniform",
            "plans": [
                {"plan": "Weird", "period": "month", "spreadRatio": 1, "prices": {
                    "us": {"amount": 5, "currency": "USD", "formatted": "$5", "usd": True},
                    "gb": {"amount": 4, "currency": "GBP", "formatted": "£4", "usd": float("nan")},
                    "de": {"amount": 3, "currency": "EUR", "formatted": "€3", "usd": float("inf")}}},
                {"plan": "Real", "period": "month", "spreadRatio": 1, "prices": {
                    "us": {"amount": 7, "currency": "USD", "formatted": "$7", "usd": 7}}},
            ],
        },
    })
    res = p_context.context_price(make_args(url="https://www.context.dev/pricing"))
    assert [r["title"] for r in res["results"]] == ["Real", "Weird"]
    weird = res["results"][1]
    assert weird["snippet"] == "DE: €3 · GB: £4 · US: $5"
    assert "USD" not in weird["snippet"]
    assert "Real" in res["results"][0]["title"] and "USD 7.00" in res["results"][0]["snippet"]


def test_price_insufficient_data_keeps_priced_plans_and_notes(fake_http):
    core.NOTES.clear()
    fake_http.add("GET", "price.context.dev", {
        "code": 200, "status": 20000,
        "data": {
            "url": "https://www.notion.com/pricing", "title": "Notion",
            "verdict": "insufficient_data", "headline": None,
            "plans": [{"plan": "Plus", "period": "month", "spreadRatio": None, "prices": {
                "gb": {"amount": 8.5, "currency": "GBP", "formatted": "£8.50/mo", "usd": 10.86}}}],
            "countries": [{"country": "gb", "status": "priced"}],
        },
    })
    res = p_context.context_price(make_args(url="https://www.notion.com/pricing", countries=["gb"]))
    assert res["mode"] == "insufficient_data"
    assert [r["title"] for r in res["results"]] == ["Plus"]
    assert (res["results"][0]["price"], res["results"][0]["currency"]) == (8.5, "GBP")
    assert "GB: £8.50/mo (USD 10.86)" in res["results"][0]["snippet"]
    assert any("insufficient_data" in n and "cannot be compared" in n for n in core.NOTES)


def test_price_insufficient_data_with_nothing_priced_is_empty(fake_http):
    fake_http.add("GET", "price.context.dev", {
        "code": 200, "status": 20000,
        "data": {"url": "https://example.com/", "verdict": "insufficient_data",
                 "plans": [{"plan": "Plus", "period": "month", "prices": {}}], "countries": []}})
    with pytest.raises(core.ProviderError) as e:
        p_context.context_price(make_args(url="https://example.com/"))
    assert e.value.kind == "empty"


def test_price_keyless_credit_error_does_not_pause_context(fake_http):
    fake_http.add("GET", "price.context.dev", core.ProviderError("exhausted", "payment required", 402))
    with pytest.raises(core.AllFailed) as e:
        core.run_chain("price", ["context"], {"context": p_context.context_price},
                       lambda p, fn: fn(make_args(url="https://www.context.dev/pricing")))
    assert e.value.attempts[0][1] == "exhausted"
    assert core.paused("context") is None


def test_price_keyed_credit_error_still_pauses_context(fake_http):
    fake_http.add("GET", "price.context.dev", core.ProviderError("exhausted", "payment required", 402))
    with pytest.raises(core.AllFailed):
        core.run_chain("price", ["context"], {"context": p_context.context_price},
                       lambda p, fn: fn(make_args(url="https://www.context.dev/pricing", fresh=True)))
    assert core.paused("context") is not None
