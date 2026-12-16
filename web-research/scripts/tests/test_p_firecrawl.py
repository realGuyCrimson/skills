"""Offline request/response tests for the Firecrawl everyday adapters (fake_http; no network)."""

import datetime as dt

import pytest

from wscore import core, p_firecrawl
from wscore.testing import make_args


def _web(x):
    return {"success": True, "data": {"web": [{"url": "https://a.com/x", "title": "A",
                                               "description": "desc", "position": 1}]}}


def test_search_content_none_opt_out_of_highlights(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.firecrawl.dev/v2/search", _web(1))
    res = p_firecrawl.firecrawl_search(make_args(query="x", num=3, content="none"))
    body = fake_http.calls[0]["body"]
    assert body == {"query": "x", "limit": 3, "highlights": False}
    assert res["results"][0]["url"] == "https://a.com/x"
    assert res["mode"] == "web"
    assert any("2 credits" in n for n in core.NOTES)


def test_search_news_asks_one_source_only(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/search",
                  {"success": True, "data": {"news": [{"url": "https://n.com/1", "title": "N",
                                                       "snippet": "s", "date": "today"}]}})
    res = p_firecrawl.firecrawl_search(make_args(query="x", num=5, type="news", content="none"))
    body = fake_http.calls[0]["body"]
    assert body["sources"] == ["news"]
    assert body["limit"] == 5
    assert "web" not in body.get("sources", [])
    assert res["results"][0]["date"] == "today"


def test_search_location_replaces_undocumented_country(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/search", _web(1))
    p_firecrawl.firecrawl_search(make_args(query="x", num=2, country="de"))
    body = fake_http.calls[0]["body"]
    assert body["location"] == "DE"
    assert "country" not in body


def test_search_explicit_location_wins(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/search", _web(1))
    p_firecrawl.firecrawl_search(make_args(query="x", num=2, country="US", location="Germany"))
    assert fake_http.calls[0]["body"]["location"] == "Germany"


def test_search_zdr_enterprise_and_cost_note(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.firecrawl.dev/v2/search", _web(1))
    res = p_firecrawl.firecrawl_search(make_args(query="x", num=15, content="none", zdr=True))
    assert fake_http.calls[0]["body"]["enterprise"] == ["zdr"]
    assert res["mode"].startswith("web zdr")
    assert any("20 credits" in n for n in core.NOTES)


def test_search_text_notes_scrape_cost(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.firecrawl.dev/v2/search",
                  {"success": True, "data": {"web": [{"url": "https://a.com/x", "markdown": "# full text"}]}})
    res = p_firecrawl.firecrawl_search(make_args(query="x", num=1, content="text"))
    assert fake_http.calls[0]["body"]["scrapeOptions"] == {"formats": ["markdown"], "onlyMainContent": True}
    assert res["results"][0]["snippet"] == "# full text"
    assert any("adding 1 credit" in n for n in core.NOTES)


def test_search_code_developer_post_with_filters(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/search/developer",
                  {"success": True, "results": [
                      {"id": "issue:owner/repo#1", "url": "https://github.com/owner/repo/issues/1",
                       "passages": [{"text": "retry after 429"}]},
                      {"id": "doc:docs.example", "url": "https://docs.example/retries"}]})
    a = make_args(query="retries", num=4, type="code", repo="owner/repo", lang_filter="Rust",
                  types="issue,pull_request", sources=["docs.firecrawl.dev"], skills="only",
                  topic="async", license="MIT", min_stars=10, max_stars=500, archived=True, fork=True)
    res = p_firecrawl.firecrawl_search(a)
    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/v2/search/developer")
    assert call["body"] == {"query": "retries", "k": 4, "passages": 2,
                            "types": ["issue", "pull_request"], "repos": ["owner/repo"],
                            "sources": ["docs.firecrawl.dev"], "skills": "only", "language": "Rust",
                            "topic": "async", "license": "MIT", "min_stars": 10, "max_stars": 500,
                            "archived": True, "fork": True}
    assert res["results"][0]["extra"] == "issue"
    assert res["results"][0]["snippet"] == "retry after 429"


def test_search_code_developer_ignores_human_language(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/search/developer",
                  {"success": True, "results": [{"id": "doc:docs.example", "url": "https://docs.example/x"}]})
    p_firecrawl.firecrawl_search(make_args(query="retries", num=2, type="code", language="de"))
    body = fake_http.calls[0]["body"]
    assert "language" not in body


def test_search_papers_index_uses_research_endpoint(fake_http):
    fake_http.add("GET", "api.firecrawl.dev/v2/search/research/papers",
                  {"success": True, "results": [
                      {"paperId": "2014215642691656232", "primaryId": "arxiv:2105.05233",
                       "title": "Diffusion Models Beat GANs", "abstract": "We show...",
                       "authors": ["Prafulla Dhariwal", "Alex Nichol"],
                       "createdDate": "2021-05-11"}]})
    a = make_args(query="diffusion", num=2, type="papers", papers_index=True, authors=["Dhariwal"],
                  categories="cs.LG", since=dt.datetime(2021, 1, 1, tzinfo=dt.timezone.utc),
                  until=dt.datetime(2022, 1, 1, tzinfo=dt.timezone.utc), papers_sort="date_desc")
    res = p_firecrawl.firecrawl_search(a)
    call = fake_http.calls[0]
    assert call["method"] == "GET"
    assert call["url"].endswith("/v2/search/research/papers")
    assert call["params"] == {"query": "diffusion", "k": 2, "authors": ["Dhariwal"], "categories": ["cs.LG"],
                              "from": "2021-01-01", "to": "2022-01-01", "sort": "date_desc"}
    assert res["results"][0]["url"] == "https://arxiv.org/abs/2105.05233"
    assert res["results"][0]["author"] == "Prafulla Dhariwal, Alex Nichol"
    assert res["mode"].startswith("research-index")


def test_search_papers_without_flag_keeps_research_category(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/search", _web(1))
    p_firecrawl.firecrawl_search(make_args(query="x", num=3, type="papers"))
    assert fake_http.calls[0]["body"]["categories"] == ["research"]


def test_search_law_gov_endpoint_and_filters(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.firecrawl.dev/v2/search/gov",
                  {"success": True, "data": {"gov": [
                      {"url": "https://supreme.justia.com/cases/federal/us/555/223/",
                       "title": "Pearson v. Callahan", "description": "Qualified immunity...",
                       "position": 1, "jurisdiction": "us", "court": "scotus",
                       "courtType": "federal-supreme"}]}})
    res = p_firecrawl.firecrawl_search_law(make_args(query="qualified immunity", num=5,
                                                    jurisdiction="us-ca", court="ca9"))
    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/v2/search/gov")
    assert call["body"] == {"query": "qualified immunity", "k": 5, "sources": ["gov"],
                            "jurisdiction": "us-ca", "court": "ca9"}
    assert res["results"][0]["extra"] == "us · scotus · federal-supreme"
    assert res["mode"].startswith("gov-index")
    assert any("free" in n for n in core.NOTES)


def test_search_images_shape(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/search",
                  {"success": True, "data": {"images": [
                      {"title": "Quickstart", "imageUrl": "https://img.example/logo.png",
                       "imageWidth": 100, "imageHeight": 50, "url": "https://docs.example/", "position": 1}]}})
    res = p_firecrawl.firecrawl_search_images(make_args(query="logo", num=2))
    call = fake_http.calls[0]
    assert call["body"] == {"query": "logo", "sources": ["images"], "limit": 2}
    r = res["results"][0]
    assert r["image_url"] == "https://img.example/logo.png"
    assert r["url"] == "https://img.example/logo.png"
    assert r["extra"] == "100x50 · https://docs.example/"
    assert res["mode"] == "images"


def test_fetch_question_sends_one_llm_format(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape",
                  {"success": True, "data": {"markdown": "# page", "highlights": ["the exact passage"],
                                             "metadata": {"url": "https://a.com/x", "title": "T"}}})
    res = p_firecrawl.firecrawl_fetch("https://a.com/x", make_args(question="what is it"))
    body = fake_http.calls[0]["body"]
    assert body["formats"] == ["markdown", {"type": "highlights", "query": "what is it"}]
    assert res["passages"] == ["the exact passage"]
    assert res["answer"] is None
    assert body["url"] == "https://a.com/x"
    assert any("5 credits/page" in n for n in core.NOTES)


def test_fetch_answer_only_uses_question_format(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape",
                  {"success": True, "data": {"markdown": "# page", "answer": "42",
                                             "metadata": {"url": "https://a.com/x", "title": "T"}}})
    res = p_firecrawl.firecrawl_fetch("https://a.com/x", make_args(question="what is it", answer_only=True))
    assert fake_http.calls[0]["body"]["formats"] == ["markdown", {"type": "question", "question": "what is it"}]
    assert res["answer"] == "42"
    assert res["passages"] == []


def test_fetch_options_proxy_zdr_lockdown_redact(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape",
                  {"success": True, "data": {"markdown": "x" * 2000, "metadata": {"url": "https://a.com/x"}}})
    a = make_args(proxy="stealth", zdr=True, lockdown=True, redact_pii=True)
    p_firecrawl.firecrawl_fetch("https://a.com/x", a)
    body = fake_http.calls[0]["body"]
    assert body["proxy"] == "enhanced"
    assert body["zeroDataRetention"] is True
    assert body["lockdown"] is True
    assert body["redactPII"] is True
    assert any("cache-only" in n for n in core.NOTES)


def test_fetch_stealth_still_maps_to_enhanced(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape",
                  {"success": True, "data": {"markdown": "x" * 2000, "metadata": {"url": "https://a.com/x"}}})
    p_firecrawl.firecrawl_fetch("https://a.com/x", make_args(stealth=True))
    assert fake_http.calls[0]["body"]["proxy"] == "enhanced"


def test_fetch_accepts_documented_proxy_mode(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape",
                  {"success": True, "data": {"markdown": "x" * 2000, "metadata": {"url": "https://a.com/x"}}})
    p_firecrawl.firecrawl_fetch("https://a.com/x", make_args(proxy="AUTO"))
    assert fake_http.calls[0]["body"]["proxy"] == "auto"


@pytest.mark.parametrize("proxy", ["http://u:p@proxy.example.net:8080", "US"])
def test_fetch_refuses_proxy_firecrawl_cannot_honour(fake_http, proxy):
    # a.proxy is host:port for context.dev or a country code for the agent; neither may reach Firecrawl
    with pytest.raises(core.ProviderError) as e:
        p_firecrawl.firecrawl_fetch("https://a.com/x", make_args(proxy=proxy))
    assert e.value.kind == "unsupported"
    assert "proxy.example.net" not in str(e.value.msg)
    assert fake_http.calls == []


def test_interact_scrapes_prompts_and_stops(fake_http):
    core.NOTES.clear()
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape/sc-1/interact",
                  {"success": True, "output": "the price is 10", "result": "snapshot", "exitCode": 0})
    fake_http.add("DELETE", "api.firecrawl.dev/v2/scrape/sc-1/interact", {"success": True})
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape",
                  {"success": True, "data": {"metadata": {"scrapeId": "sc-1"}}})
    res = p_firecrawl.firecrawl_interact("https://shop.example/p", "find the price", make_args())
    assert [c["method"] for c in fake_http.calls] == ["POST", "POST", "DELETE"]
    assert fake_http.calls[0]["url"].endswith("/v2/scrape")
    assert fake_http.calls[0]["body"] == {"url": "https://shop.example/p", "formats": ["markdown"]}
    assert fake_http.calls[1]["body"] == {"prompt": "find the price"}
    assert res == {"result": "the price is 10", "run": "sc-1"}
    assert any("1-minute minimum" in n for n in core.NOTES)


def test_interact_applies_schema_to_the_prompt(fake_http):
    schema = {"type": "object", "properties": {"price": {"type": "number"}}}
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape/sc-3/interact",
                  {"success": True, "output": "ok", "exitCode": 0})
    fake_http.add("DELETE", "api.firecrawl.dev/v2/scrape/sc-3/interact", {"success": True})
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape",
                  {"success": True, "data": {"metadata": {"scrapeId": "sc-3"}}})
    p_firecrawl.firecrawl_interact("https://shop.example/p", "find the price", make_args(schema=schema))
    prompt = fake_http.calls[1]["body"]["prompt"]
    assert prompt.startswith("find the price")
    assert "JSON Schema" in prompt
    assert '"price"' in prompt


def test_interact_stops_session_on_error(fake_http):
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape/sc-2/interact", core.ProviderError("http", "boom", 500))
    fake_http.add("DELETE", "api.firecrawl.dev/v2/scrape/sc-2/interact", {"success": True})
    fake_http.add("POST", "api.firecrawl.dev/v2/scrape",
                  {"success": True, "data": {"metadata": {"scrapeId": "sc-2"}}})
    with pytest.raises(core.ProviderError):
        p_firecrawl.firecrawl_interact("https://a.com", "do it", make_args())
    assert fake_http.calls[-1]["method"] == "DELETE"


def test_usage_reads_credit_usage(fake_http):
    fake_http.add("GET", "api.firecrawl.dev/v2/team/credit-usage",
                  {"success": True, "data": {"remainingCredits": 1234, "planCredits": 5000,
                                             "billingPeriodEnd": "2027-01-01T00:00:00Z"}})
    lines = p_firecrawl.usage()
    assert fake_http.calls[0]["method"] == "GET"
    assert lines[0] == "firecrawl: 1,234 credits left (plan allotment 5,000)"
    assert lines[1] == "firecrawl: billing period ends 2027-01-01"


def test_usage_returns_empty_when_unavailable(fake_http):
    fake_http.add("GET", "api.firecrawl.dev/v2/team/credit-usage", core.ProviderError("network", "down"))
    assert p_firecrawl.usage() == []


def test_caps_names_and_keyless():
    assert set(p_firecrawl.CAPS) >= {"search", "search_images", "search_law", "fetch", "interact"}
    assert p_firecrawl.KEYLESS == {}
