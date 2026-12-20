"""Offline tests for wscore.p_exa (Exa adapters)."""

import datetime as dt

import pytest

from wscore import core, p_exa
from wscore.core import ProviderError
from wscore.testing import make_args

UTC = dt.timezone.utc


@pytest.fixture(autouse=True)
def _clear_notes():
    core.NOTES.clear()
    yield
    core.NOTES.clear()


def _notes():
    return " | ".join(core.NOTES)


def test_exa_base_defaults_to_us(monkeypatch):
    monkeypatch.delitem(core.ENV, "EXA_BASE_URL", raising=False)
    monkeypatch.delitem(core.ENV, "WS_EU", raising=False)
    assert p_exa.exa_base() == "https://api.exa.ai"


def test_exa_base_honours_ws_eu_and_exa_base_url(monkeypatch):
    monkeypatch.delitem(core.ENV, "EXA_BASE_URL", raising=False)
    monkeypatch.setitem(core.ENV, "WS_EU", "1")
    assert p_exa.exa_base() == "https://api.eu.exa.ai"
    monkeypatch.setitem(core.ENV, "EXA_BASE_URL", "https://api.eu.exa.ai/")
    assert p_exa.exa_base() == "https://api.eu.exa.ai"


def test_search_uses_eu_endpoint_when_ws_eu(monkeypatch, fake_http):
    monkeypatch.setitem(core.ENV, "WS_EU", "1")
    monkeypatch.delitem(core.ENV, "EXA_BASE_URL", raising=False)
    fake_http.add("POST", "api.eu.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A"}]})
    p_exa.exa_search(make_args(query="x"))
    assert fake_http.calls[0]["url"].startswith("https://api.eu.exa.ai/search")


def test_search_basic_body_and_parse(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"url": "https://a.com/x", "title": "A", "publishedDate": "2026-01-01",
                                "highlights": ["hi"]}]})
    res = p_exa.exa_search(make_args(query="x", num=3))
    body = fake_http.calls[0]["body"]
    assert body == {"query": "x", "numResults": 3, "type": "auto", "contents": {"highlights": {"maxCharacters": 600}}}
    assert res["results"][0] == {"title": "A", "url": "https://a.com/x", "date": "2026-01-01", "author": "",
                                 "snippet": "hi"}
    assert res["mode"] == "auto"


def test_search_papers_maps_publication_and_dates(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://p.com", "title": "P"}]})
    p_exa.exa_search(make_args(query="diffusion", type="papers", num=5,
                               since=dt.datetime(2026, 6, 1, tzinfo=UTC)))
    body = fake_http.calls[0]["body"]
    assert body["category"] == "publication"
    assert body["startPublishedDate"].startswith("2026-06-01")
    for legacy in ("startCrawlDate", "endCrawlDate", "useAutoprompt"):
        assert legacy not in body


def test_lite_drops_rejected_parameters(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A", "highlights": ["x"]}]})
    p_exa.exa_search(make_args(query="x", num=3, fast=True, max_age_hours=24, alt_query=["a", "b"]))
    body = fake_http.calls[0]["body"]
    assert body["type"] == "lite"
    assert "maxAgeHours" not in body["contents"]
    assert "additionalQueries" not in body
    assert "maxAgeHours" in _notes() and "additionalQueries" in _notes()
    assert "cached" in _notes()


def test_fast_plus_schema_switches_to_auto_and_returns_grounding(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [], "output": {"content": {"answer": "42"},
                                             "grounding": [{"field": "answer", "citations": [], "confidence": "high"}]}})
    res = p_exa.exa_search(make_args(query="x", fast=True, schema={"type": "object"}))
    body = fake_http.calls[0]["body"]
    assert body["type"] == "auto"
    assert body["outputSchema"] == {"type": "object"}
    assert res["synthesis"] == '{"answer": "42"}'
    assert res["grounding"][0]["field"] == "answer"
    assert "outputSchema" in _notes()


def test_snapshot_as_of_sent_on_search(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A"}]})
    p_exa.exa_search(make_args(query="x", as_of=dt.datetime(2026, 6, 1, tzinfo=UTC)))
    assert fake_http.calls[0]["body"]["contents"]["snapshotAsOf"] == "2026-06-01T00:00:00.000Z"


def test_snapshot_403_becomes_unsupported(fake_http):
    fake_http.add("POST", "api.exa.ai/search", core.ProviderError("forbidden", "SNAPSHOT_NOT_ON_PLAN", 403))
    with pytest.raises(core.ProviderError) as e:
        p_exa.exa_search(make_args(query="x", as_of=dt.datetime(2026, 6, 1, tzinfo=UTC)))
    assert e.value.kind == "unsupported"


def test_fetch_snapshot_and_403(fake_http):
    fake_http.add("POST", "api.exa.ai/contents", {"results": [{"url": "https://a.com", "title": "A", "text": "body " * 300}]})
    res = p_exa.exa_fetch("https://a.com", make_args(as_of=dt.datetime(2026, 6, 1, tzinfo=UTC), question=None))
    body = fake_http.calls[0]["body"]
    assert body["snapshotAsOf"] == "2026-06-01T00:00:00.000Z"
    assert res["title"] == "A"


def test_fetch_snapshot_missing_entitlement_is_unsupported(fake_http):
    fake_http.add("POST", "api.exa.ai/contents", core.ProviderError("forbidden", "SNAPSHOT_NOT_ON_PLAN", 403))
    with pytest.raises(core.ProviderError) as e:
        p_exa.exa_fetch("https://a.com", make_args(as_of=dt.datetime(2026, 6, 1, tzinfo=UTC)))
    assert e.value.kind == "unsupported"


def test_dynamic_flag_is_only_a_note_and_keeps_content(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A", "highlights": ["h"]}]})
    p_exa.exa_search(make_args(query="x", dynamic=True, content="text"))
    call = fake_http.calls[0]
    assert "Exa-Beta" not in call["headers"]
    assert call["body"]["contents"] == {"text": {"maxCharacters": 2000}}
    assert "dynamic highlights are now the default" in _notes()


def test_dynamic_on_lite_sends_no_beta_header_or_dynamic_field(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A", "highlights": ["h"]}]})
    p_exa.exa_search(make_args(query="x", fast=True, dynamic=True))
    call = fake_http.calls[0]
    assert "Exa-Beta" not in call["headers"]
    assert call["body"]["type"] == "lite"
    assert call["body"]["contents"] == {"highlights": {"maxCharacters": 600}}
    assert "dynamic" not in call["body"]["contents"]["highlights"]
    assert "dynamic highlights are now the default" in _notes()


def test_alt_query_only_for_deep(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A"}]})
    p_exa.exa_search(make_args(query="x", deep=True, alt_query=["one", "two"]))
    assert fake_http.calls[0]["body"]["additionalQueries"] == ["one", "two"]


def test_user_location_with_coordinates(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A"}]})
    p_exa.exa_search(make_args(query="x", country="us", lat=37.7749, lon=-122.4194))
    assert fake_http.calls[0]["body"]["userLocation"] == {"country": "US", "latitude": 37.7749,
                                                          "longitude": -122.4194}


def test_domains_normalized_keeping_paths_and_wildcards(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A"}]})
    p_exa.exa_search(make_args(query="x", include=["https://exa.ai/blog/", "*.substack.com"],
                               exclude=["https://x.com/a/"]))
    body = fake_http.calls[0]["body"]
    assert body["includeDomains"] == ["exa.ai/blog", "*.substack.com"]
    assert body["excludeDomains"] == ["x.com/a"]


def test_language_is_a_note_not_a_parameter(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://a.com", "title": "A"}]})
    p_exa.exa_search(make_args(query="x", language="de"))
    assert "language" not in fake_http.calls[0]["body"]
    assert "query's language" in _notes()


def test_warnings_and_notices_become_notes(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"url": "https://a.com", "title": "A"}],
                   "warnings": [{"code": "IGNORED_FIELD", "path": "/x", "message": "ignored x"}],
                   "notices": [{"code": "RESTRICTIONS_RELAXED", "message": "site: filter relaxed"}]})
    p_exa.exa_search(make_args(query="x"))
    assert "IGNORED_FIELD" in _notes()
    assert "RESTRICTIONS_RELAXED" in _notes()


def test_search_podcasts_prefixes_query(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"url": "https://pod.com/1", "title": "Episode 1", "author": "Show", "highlights": ["hi"]}]})
    res = p_exa.exa_search_podcasts(make_args(query="ai safety"))
    body = fake_http.calls[0]["body"]
    assert body["query"] == "podcast episode ai safety"
    assert body["type"] == "auto"
    assert "highlights" in body["contents"]
    assert res["mode"] == "podcasts"
    assert res["results"][0]["url"] == "https://pod.com/1"


def test_places_builds_location_and_extracts_fields(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"title": "Cafe", "url": "https://c.com/1", "highlights": ["good coffee"],
                                "entities": [{"type": "place", "properties": {
                                    "address": "1 Main St", "coordinates": {"latitude": 37.7, "longitude": -122.4},
                                    "rating": 4.5, "phone": "555-0100", "openingHours": "9-5"}}]}]})
    res = p_exa.exa_places(make_args(query="coffee", lat=37.7, lon=-122.4, num=3))
    body = fake_http.calls[0]["body"]
    assert body["userLocation"] == {"latitude": 37.7, "longitude": -122.4}
    assert res["mode"] == "places"
    row = res["results"][0]
    assert row["name"] == "Cafe"
    assert row["address"] == "1 Main St"
    assert row["lat"] == 37.7 and row["lon"] == -122.4
    assert row["rating"] == 4.5 and row["phone"] == "555-0100"


def test_places_near_is_added_to_the_query(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"title": "Ramen", "url": "https://r.com"}]})
    p_exa.exa_places(make_args(query="ramen", near="Sunset District", country="US"))
    body = fake_http.calls[0]["body"]
    assert body["query"] == "ramen near Sunset District"
    assert body["userLocation"] == "US"


def test_similar_uses_contents_then_search(fake_http):
    fake_http.add("POST", "api.exa.ai/contents",
                  {"results": [{"url": "https://a.com/src", "title": "Source title", "text": "some source text"}]})
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"url": "https://b.com", "title": "B", "highlights": ["liked"]}]})
    res = p_exa.exa_similar(make_args(url="https://a.com/src", num=5))
    assert [c["url"].split("/")[-1] for c in fake_http.calls][:2] == ["contents", "search"]
    search = fake_http.calls[1]["body"]
    assert search["query"].startswith("Pages similar to: Source title")
    assert "a.com" in search["excludeDomains"]
    assert res["mode"].startswith("search")
    assert "/findSimilar is deprecated" in _notes()


def test_similar_falls_back_to_findsimilar(fake_http):
    fake_http.add("POST", "api.exa.ai/contents", {"results": []})
    fake_http.add("POST", "api.exa.ai/findSimilar",
                  {"results": [{"url": "https://b.com", "title": "B", "highlights": ["x"]}]})
    res = p_exa.exa_similar(make_args(url="https://a.com/src", num=5))
    assert res["mode"].startswith("findSimilar")
    assert "deprecated /findSimilar fallback" in _notes()


def test_research_ultra_budget_follow_up_and_cost(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {"id": "r1", "status": "running"})
    fake_http.add("GET", "api.exa.ai/agent/runs/r1",
                  {"id": "r1", "status": "completed", "stopReason": "schema_satisfied",
                   "output": {"text": "done", "grounding": [{"field": "x"}]},
                   "costDollars": {"total": 0.4}, "usage": {"agentComputeUnits": 3}})
    res = p_exa.exa_research(make_args(effort="ultra", budget_usd=10, max_duration=1800,
                                       continue_id="prev1", schema={"type": "text"}))
    body = fake_http.calls[0]["body"]
    assert body["effort"] == "ultra"
    assert body["budget"] == {"maxCostDollars": 10.0, "maxDurationSeconds": 1800}
    assert body["previousRunId"] == "prev1"
    assert res["text"] == "done"
    assert res["stop"] == "schema_satisfied"
    assert res["cost"] == {"total": 0.4}
    assert res["usage"] == {"agentComputeUnits": 3}


def test_research_ultra_without_budget_downgrades_to_xhigh(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {"id": "r2", "status": "running"})
    fake_http.add("GET", "api.exa.ai/agent/runs/r2", {"id": "r2", "status": "completed", "output": {"text": "ok"}})
    p_exa.exa_research(make_args(effort="ultra"))
    body = fake_http.calls[0]["body"]
    assert body["effort"] == "xhigh"
    assert "budget" not in body
    assert "needs --budget" in _notes()


def test_research_duration_dropped_for_non_ultra(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {"id": "r3", "status": "running"})
    fake_http.add("GET", "api.exa.ai/agent/runs/r3", {"id": "r3", "status": "completed", "output": {"text": "ok"}})
    p_exa.exa_research(make_args(effort="high", max_duration=600))
    assert "budget" not in fake_http.calls[0]["body"]
    assert "only with effort ultra" in _notes()


def test_cancel_posts_stop(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs/r9/stop", {"id": "r9", "status": "stopped"})
    assert p_exa.cancel_exa_research("r9") == "stopped"
    assert fake_http.calls[0]["method"] == "POST"


def test_search_law_restricts_to_legal_path_and_maps_dates(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"url": "https://exa.ai/library/legal/opinion/case-1", "title": "Case",
                                "publishedDate": "2026-03-04", "highlights": ["holding"],
                                "jurisdiction": "US-CA", "court": "court-of-appeal"}]})
    res = p_exa.exa_search_law(make_args(query="non-compete", num=5, type="law",
                                         since=dt.datetime(2026, 1, 1, tzinfo=UTC),
                                         until=dt.datetime(2026, 6, 1, tzinfo=UTC)))
    body = fake_http.calls[0]["body"]
    assert body["includeDomains"] == ["exa.ai/library/legal"]
    assert body["numResults"] == 5
    assert body["startPublishedDate"].startswith("2026-01-01")
    assert body["endPublishedDate"].startswith("2026-06-01")
    assert body["type"] == "auto"
    assert res["mode"] == "auto/legal-library"
    assert res["results"][0] == {"title": "Case", "url": "https://exa.ai/library/legal/opinion/case-1",
                                 "date": "2026-03-04", "snippet": "holding",
                                 "extra": "US-CA · court-of-appeal"}


def test_search_law_folds_jurisdiction_and_court_into_query_with_note(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [{"url": "https://exa.ai/library/legal/opinion/1",
                                                             "title": "Case"}]})
    p_exa.exa_search_law(make_args(query="non-compete", jurisdiction="California", court="appeals"))
    body = fake_http.calls[0]["body"]
    assert body["query"] == "non-compete jurisdiction California court appeals"
    assert "jurisdiction" not in body and "court" not in body
    assert "no jurisdiction or court filter" in _notes()


def test_search_law_lite_keeps_legal_path_drops_include_and_clamps_num(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"url": "https://exa.ai/library/legal/legislation/act", "title": "Act"}]})
    res = p_exa.exa_search_law(make_args(query="x", type="law", fast=True, num=150,
                                         include=["courtlistener.com"]))
    body = fake_http.calls[0]["body"]
    assert body["type"] == "lite"
    assert body["numResults"] == 100
    assert body["includeDomains"] == ["exa.ai/library/legal"]
    assert res["mode"] == "lite/legal-library"
    assert "at most 100" in _notes() and "--include was dropped" in _notes()


def test_search_law_empty_raises_empty(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": []})
    with pytest.raises(ProviderError) as e:
        p_exa.exa_search_law(make_args(query="x", type="law"))
    assert e.value.kind == "empty"


def test_search_law_honours_content_none_and_text(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"url": "https://exa.ai/library/legal/1", "title": "Case", "highlights": ["h"]}]}, once=True)
    p_exa.exa_search_law(make_args(query="x", type="law", content="none"))
    assert "contents" not in fake_http.calls[0]["body"]
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"url": "https://exa.ai/library/legal/1", "title": "Case", "text": "body"}]})
    p_exa.exa_search_law(make_args(query="x", type="law", content="text"))
    assert fake_http.calls[1]["body"]["contents"] == {"text": {"maxCharacters": 2000}}


def test_search_law_deep_uses_deep_default_timeout(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  {"results": [{"url": "https://exa.ai/library/legal/1", "title": "Case", "highlights": ["h"]}]})
    p_exa.exa_search_law(make_args(query="x", type="law", deep=True))
    assert fake_http.calls[0]["timeout"] == 120


def test_caps_expose_the_new_ops():
    assert p_exa.CAPS["search_podcasts"] is p_exa.exa_search_podcasts
    assert p_exa.CAPS["search_law"] is p_exa.exa_search_law
    assert p_exa.CAPS["places"] is p_exa.exa_places
    assert p_exa.CAPS["search_as_of"] is p_exa.exa_search
    assert p_exa.CANCEL["exa-research"] is p_exa.cancel_exa_research
    assert not hasattr(p_exa, "usage")


# --------------------------------------------------------------------------- cost guards and error routing


def test_research_auto_without_budget_uses_fixed_low_effort(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {"id": "r4", "status": "running"})
    fake_http.add("GET", "api.exa.ai/agent/runs/r4", {"id": "r4", "status": "completed", "output": {"text": "ok"}})
    p_exa.exa_research(make_args())
    body = fake_http.calls[0]["body"]
    assert body["effort"] == "low"
    assert "budget" not in body
    assert "metered" in _notes() and "--budget" in _notes()


def test_research_auto_with_budget_keeps_metered_auto(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {"id": "r5", "status": "running"})
    fake_http.add("GET", "api.exa.ai/agent/runs/r5", {"id": "r5", "status": "completed", "output": {"text": "ok"}})
    p_exa.exa_research(make_args(effort="auto", budget_usd=5))
    body = fake_http.calls[0]["body"]
    assert body["effort"] == "auto"
    assert body["budget"] == {"maxCostDollars": 5.0}


def test_search_empty_output_dict_raises_empty(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [], "output": {}})
    with pytest.raises(core.ProviderError) as e:
        p_exa.exa_search(make_args(query="x"))
    assert e.value.kind == "empty"


def test_search_empty_output_content_raises_empty(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [], "output": {"content": {}}})
    with pytest.raises(core.ProviderError) as e:
        p_exa.exa_search(make_args(query="x"))
    assert e.value.kind == "empty"


def test_snapshot_code_mapped_to_exhausted_still_becomes_unsupported(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  core.ProviderError("exhausted", "SNAPSHOT_TRIAL_EXHAUSTED: snapshot allowance used up", 403))
    with pytest.raises(core.ProviderError) as e:
        p_exa.exa_search(make_args(query="x", as_of=dt.datetime(2026, 6, 1, tzinfo=UTC)))
    assert e.value.kind == "unsupported"


def test_real_exhausted_without_snapshot_code_is_not_downgraded(fake_http):
    fake_http.add("POST", "api.exa.ai/search",
                  core.ProviderError("exhausted", "monthly credit allowance used up", 403))
    with pytest.raises(core.ProviderError) as e:
        p_exa.exa_search(make_args(query="x", as_of=dt.datetime(2026, 6, 1, tzinfo=UTC)))
    assert e.value.kind == "exhausted"


def test_similar_exhausted_is_not_swallowed(fake_http):
    fake_http.add("POST", "api.exa.ai/contents", core.ProviderError("exhausted", "out of credits", 402))
    with pytest.raises(core.ProviderError) as e:
        p_exa.exa_similar(make_args(url="https://a.com/src", num=5))
    assert e.value.kind == "exhausted"
    assert len(fake_http.calls) == 1


def test_similar_rate_limit_on_search_is_not_swallowed(fake_http):
    fake_http.add("POST", "api.exa.ai/contents",
                  {"results": [{"url": "https://a.com/src", "title": "Source title", "text": "some source text"}]})
    fake_http.add("POST", "api.exa.ai/search", core.ProviderError("rate", "too many requests", 429))
    with pytest.raises(core.ProviderError) as e:
        p_exa.exa_similar(make_args(url="https://a.com/src", num=5))
    assert e.value.kind == "rate"
    assert len(fake_http.calls) == 2



def test_research_budget_below_exa_minimum_is_refused_not_rounded_up(fake_http):
    with pytest.raises(ProviderError) as e:
        p_exa.exa_research(make_args(effort="ultra", budget_usd=0.25, schema=None))
    assert e.value.kind == "unsupported" and "$1" in e.value.msg
    assert not fake_http.calls
    with pytest.raises(ProviderError):
        p_exa.exa_research(make_args(effort="low", budget_usd=0, schema=None))
    with pytest.raises(ProviderError):
        p_exa.exa_research(make_args(effort="low", budget_usd="abc", schema=None))
    assert not fake_http.calls


def test_research_max_effort_maps_to_ultra(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {"id": "r3", "status": "running"})
    fake_http.add("GET", "api.exa.ai/agent/runs/r3", {"id": "r3", "status": "completed", "output": {"text": "ok"}})
    p_exa.exa_research(make_args(effort="max", budget_usd=5, schema=None))
    assert fake_http.calls[0]["body"]["effort"] == "ultra"
