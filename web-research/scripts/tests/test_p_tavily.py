"""Offline tests for wscore.p_tavily (request shapes, parsing, new options)."""

import argparse

import pytest

from wscore import core, p_tavily
from wscore.core import ProviderError
from wscore.testing import make_args


def _no_key(monkeypatch):
    """Pretend Tavily has no API key: the keyless adapters are what the chain would pick."""
    monkeypatch.setitem(core.ENV, "TAVILY_API_KEY", "")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_HUMAN_ID", raising=False)
    monkeypatch.delenv("TAVILY_PROJECT_ID", raising=False)


@pytest.fixture(autouse=True)
def _clear_notes():
    core.NOTES.clear()
    yield
    core.NOTES.clear()


SEARCH_REPLY = {
    "query": "x",
    "results": [
        {"title": "A", "url": "https://a.com/x", "content": "hello [...] world", "score": 0.91,
         "published_date": "Tue, 11 Mar 2025 17:00:00 GMT"},
    ],
    "response_time": "0.5",
    "usage": {"credits": 1},
    "request_id": "rid-1",
}


def test_keyless_search_hits_same_endpoint_without_auth(fake_http, monkeypatch):
    _no_key(monkeypatch)
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY)
    res = p_tavily.tavily_search_keyless(make_args(query="x", num=3))

    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.tavily.com/search"
    assert call["headers"]["X-Tavily-Access-Mode"] == "keyless"
    assert "Authorization" not in call["headers"]
    assert call["body"]["query"] == "x"
    assert call["body"]["max_results"] == 3
    assert res["results"][0]["url"] == "https://a.com/x"
    assert res["results"][0]["date"] == "2025-03-11"
    assert res["mode"] == "basic, 1 credit, keyless"


def test_keyless_fetch_hits_extract_without_auth(fake_http, monkeypatch):
    _no_key(monkeypatch)
    fake_http.add("POST", "api.tavily.com/extract",
                  {"results": [{"url": "https://a.com/x", "raw_content": "# Title\n\nbody"}], "usage": {"credits": 1}})
    res = p_tavily.tavily_fetch_keyless("https://a.com/x", make_args())

    call = fake_http.calls[0]
    assert call["url"] == "https://api.tavily.com/extract"
    assert call["headers"]["X-Tavily-Access-Mode"] == "keyless"
    assert "Authorization" not in call["headers"]
    assert call["body"]["urls"] == ["https://a.com/x"]
    assert call["body"]["include_usage"] is True
    assert res["title"] == "Title"
    assert res["content"] == "# Title\n\nbody"


def test_keyless_is_registered_for_search_and_fetch():
    assert p_tavily.KEYLESS == {"search": p_tavily.tavily_search_keyless,
                                "fetch": p_tavily.tavily_fetch_keyless}


def test_keyless_fallback_covers_typed_search_ops():
    """core resolves search_<type> back to the base `search` keyless adapter, so KEYLESS needs only "search"."""
    assert core._keyless_adapter("search", "tavily") is p_tavily.tavily_search_keyless
    for t in core.SEARCH_TYPES:
        assert core._keyless_adapter(f"search_{t}", "tavily") is p_tavily.tavily_search_keyless


def test_keyless_cap_does_not_pause_the_provider(fake_http, monkeypatch):
    _no_key(monkeypatch)
    fake_http.add("POST", "api.tavily.com/search", ProviderError("exhausted", "plan limit", 432))
    with pytest.raises(ProviderError) as ei:
        p_tavily.tavily_search_keyless(make_args(query="x"))
    assert ei.value.kind == "rate"
    assert "keyless" in ei.value.msg


def test_search_builds_all_new_options(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "TAVILY_HUMAN_ID", "h_1")
    monkeypatch.setitem(core.ENV, "TAVILY_PROJECT_ID", "p_1")
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY)
    a = make_args(query="x", num=5, include=["reuters.com"], max_age_hours=24, language="fr",
                  filter_by_language=True, include_prefer=True, chunks_per_source=2, safesearch="strict",
                  time_range="week", session_id="sess-9")
    res = p_tavily.tavily_search(a)

    call = fake_http.calls[0]
    body = call["body"]
    assert body["max_age_hours"] == 24
    assert body["language"] == "fr"
    assert body["filter_by_language"] is True
    assert body["include_domains"] == ["reuters.com"]
    assert body["include_domains_mode"] == "prefer"
    assert body["chunks_per_source"] == 2
    assert body["safe_search"] is True
    assert body["time_range"] == "w"
    assert body["include_usage"] is True
    assert call["headers"]["X-Session-Id"] == "sess-9"
    assert call["headers"]["X-Human-Id"] == "h_1"
    assert call["headers"]["X-Project-ID"] == "p_1"
    assert call["headers"]["Authorization"] == "Bearer test-key"
    assert res["mode"] == "basic, 1 credit"


def test_search_include_defaults_to_restrict(fake_http):
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY)
    p_tavily.tavily_search(make_args(query="x", include=["a.com"]))
    assert fake_http.calls[0]["body"]["include_domains_mode"] == "restrict"


def test_safe_search_omitted_for_fast_with_note(fake_http):
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY)
    p_tavily.tavily_search(make_args(query="x", fast=True, safesearch="strict"))
    assert "safe_search" not in fake_http.calls[0]["body"]
    assert any("safe_search is not supported at fast" in n for n in core.NOTES)
    core.NOTES.clear()


def test_time_range_short_alias_and_since_day(fake_http):
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY, once=True)
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY, once=True)
    p_tavily.tavily_search(make_args(query="x", time_range="month"))
    assert fake_http.calls[0]["body"]["time_range"] == "m"
    p_tavily.tavily_search(make_args(query="x", since=core.now_utc() - core.dt.timedelta(hours=1)))
    assert fake_http.calls[1]["body"]["time_range"] == "d"


def test_max_age_hours_clamped_and_short_count_warned(fake_http):
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY)
    p_tavily.tavily_search(make_args(query="x", num=5, max_age_hours=900))
    assert fake_http.calls[0]["body"]["max_age_hours"] == 720
    assert any("outside -1..720" in n for n in core.NOTES)
    assert any("returned 1 of 5 results" in n for n in core.NOTES)
    core.NOTES.clear()


def test_434_retries_without_max_age_hours(fake_http):
    seen = []

    def first(call):
        seen.append(dict(call["body"]))
        return ProviderError("rate", "capacity", 434)

    fake_http.add("POST", "api.tavily.com/search", first, once=True)
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY, once=True)
    p_tavily.tavily_search(make_args(query="x", max_age_hours=0))
    assert len(fake_http.calls) == 2
    assert seen[0]["max_age_hours"] == 0
    assert "max_age_hours" not in fake_http.calls[1]["body"]
    assert any("434 flex-tier capacity" in n for n in core.NOTES)
    core.NOTES.clear()


def test_include_usage_can_be_turned_off(fake_http):
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY)
    p_tavily.tavily_search(make_args(query="x", include_usage=False))
    assert fake_http.calls[0]["body"]["include_usage"] is False


def test_extract_sends_usage_and_session_header(fake_http):
    fake_http.add("POST", "api.tavily.com/extract",
                  {"results": [{"url": "https://a.com/x", "raw_content": "plain body"}], "usage": {"credits": 2}})
    res = p_tavily.tavily_fetch("https://a.com/x", make_args(session_id="s1"))
    call = fake_http.calls[0]
    assert call["body"] == {"urls": ["https://a.com/x"], "extract_depth": "advanced", "format": "markdown",
                            "include_usage": True}
    assert call["headers"]["X-Session-Id"] == "s1"
    assert res["content"] == "plain body"
    assert any("tavily extract: 2 credits" in n for n in core.NOTES)
    core.NOTES.clear()


def test_map_and_crawl_send_include_usage(fake_http):
    fake_http.add("POST", "api.tavily.com/map",
                  {"results": ["https://a.com/x"], "usage": {"credits": 1}})
    fake_http.add("POST", "api.tavily.com/crawl",
                  {"results": [{"url": "https://a.com/x", "raw_content": "# X\n\nbody"}], "usage": {"credits": 3}})
    p_tavily.tavily_map(make_args(url="https://a.com", limit=5, search=None))
    assert fake_http.calls[0]["body"]["include_usage"] is True
    p_tavily.tavily_crawl(make_args(url="https://a.com", limit=5, depth=1,
                                    include_paths=None, exclude_paths=None))
    assert fake_http.calls[1]["body"]["include_usage"] is True
    assert any("tavily crawl: 3 credits" in n for n in core.NOTES)
    core.NOTES.clear()


def test_research_output_length_and_domains(fake_http):
    fake_http.add("POST", "api.tavily.com/research", {"request_id": "r1", "status": "pending"})
    fake_http.add("GET", "api.tavily.com/research/r1",
                  {"status": "completed", "content": "report", "sources": [{"url": "https://a.com"}]})
    inc = [f"d{i}.com" for i in range(25)]
    res = p_tavily.tavily_research(make_args(query="q", output_length="long", include=inc, exclude=["reddit.com"]))

    body = fake_http.calls[0]["body"]
    assert body["model"] == "mini"
    assert body["output_length"] == "long"
    assert len(body["include_domains"]) == 20
    assert body["exclude_domains"] == ["reddit.com"]
    assert any("at most 20 include domains" in n for n in core.NOTES)
    assert fake_http.calls[1]["url"] == "https://api.tavily.com/research/r1"
    assert res["text"] == "report"
    core.NOTES.clear()


def test_research_model_auto_only_from_env(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_TAVILY_RESEARCH_MODEL", "auto")
    fake_http.add("POST", "api.tavily.com/research", {"request_id": "r2", "status": "pending"})
    fake_http.add("GET", "api.tavily.com/research/r2", {"status": "completed", "content": "ok"})
    p_tavily.tavily_research(make_args(query="q"))
    assert fake_http.calls[0]["body"]["model"] == "auto"
    assert any("auto model" in n for n in core.NOTES)
    core.NOTES.clear()


def test_usage_parses_plan_and_credits(fake_http):
    fake_http.add("GET", "api.tavily.com/usage", {
        "key": {"usage": 150, "limit": 1000, "search_usage": 100},
        "account": {"current_plan": "Bootstrap", "plan_usage": 500, "plan_limit": 15000,
                    "paygo_usage": 25, "paygo_limit": 100},
    })
    lines = p_tavily.usage()
    assert fake_http.calls[0]["url"] == "https://api.tavily.com/usage"
    assert fake_http.calls[0]["method"] == "GET"
    assert lines[0] == "tavily plan: Bootstrap"
    assert "150 / 1000" in lines[1]
    assert any("pay-as-you-go" in x for x in lines)
    assert any("per organisation" in x for x in lines)


def test_usage_returns_empty_without_key(monkeypatch):
    _no_key(monkeypatch)
    assert p_tavily.usage() == []


def test_research_reads_optional_fields_with_getattr(fake_http):
    """A hand-built Namespace without schema/max_wait must not crash after the paid POST is started."""
    fake_http.add("POST", "api.tavily.com/research", {"request_id": "r3", "status": "pending"})
    fake_http.add("GET", "api.tavily.com/research/r3", {"status": "completed", "content": "done"})
    res = p_tavily.tavily_research(argparse.Namespace(query="q"))

    body = fake_http.calls[0]["body"]
    assert body["model"] == "mini"
    assert "output_schema" not in body
    assert res["text"] == "done"


def test_answer_reads_optional_fields_with_getattr(fake_http):
    fake_http.add("POST", "api.tavily.com/search",
                  {"answer": "42", "results": [{"title": "A", "url": "https://a.com"}]})
    res = p_tavily.tavily_answer(argparse.Namespace(question="q"))

    assert fake_http.calls[0]["body"]["search_depth"] == "basic"
    assert res["answer"] == "42"


def test_map_reads_optional_fields_with_getattr(fake_http):
    fake_http.add("POST", "api.tavily.com/map", {"results": ["https://a.com/x"]})
    p_tavily.tavily_map(argparse.Namespace(url="https://a.com"))

    body = fake_http.calls[0]["body"]
    assert body["limit"] == 200
    assert "instructions" not in body


def test_crawl_reads_optional_fields_with_getattr(fake_http):
    fake_http.add("POST", "api.tavily.com/crawl",
                  {"results": [{"url": "https://a.com/x", "raw_content": "# X\n\nbody"}]})
    p_tavily.tavily_crawl(argparse.Namespace(url="https://a.com"))

    body = fake_http.calls[0]["body"]
    assert body["limit"] == 25
    assert body["max_depth"] == 2
    assert "exclude_paths" not in body


def test_search_reads_optional_fields_with_getattr(fake_http):
    fake_http.add("POST", "api.tavily.com/search", SEARCH_REPLY)
    res = p_tavily.tavily_search(argparse.Namespace(query="x", num=3, include=[], exclude=[],
                                                   since=None, until=None, country=None))

    assert fake_http.calls[0]["body"]["search_depth"] == "basic"
    assert res["mode"] == "basic, 1 credit"
