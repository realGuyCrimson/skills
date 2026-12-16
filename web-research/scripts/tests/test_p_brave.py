"""Offline tests for the Brave everyday adapters (wscore.p_brave)."""
import pytest

from wscore import core, p_brave
from wscore.testing import make_args


@pytest.fixture(autouse=True)
def _clean_notes():
    core.NOTES.clear()
    yield
    core.NOTES.clear()


def _llm_reply(**extra):
    reply = {"grounding": {"generic": [{"url": "https://a.com/x", "title": "A", "snippets": ["one", "two"]}]},
             "sources": {"https://a.com/x": {"title": "A", "hostname": "a.com",
                                             "age": ["Monday, 1 January 2024", "2024-01-01", "2 days ago",
                                                     "2024-01-01T00:00:00Z"]}}}
    reply.update(extra)
    return reply


def test_llm_context_sends_query_fidelity_params(fake_http):
    fake_http.add("GET", "api.search.brave.com/res/v1/llm/context", _llm_reply())
    res = p_brave.brave_search(make_args(query="rust borrow checker", num=3))
    call = fake_http.calls[0]
    p = call["params"]
    assert call["headers"]["Api-Version"] == "2026-07-31"
    assert p["spellcheck"] == "false"
    assert p["operators"] == "true"
    assert p["operators_fallback"] == "false"
    assert p["include_fetch_metadata"] == "true"
    assert p["safesearch"] is None
    assert "enable_source_metadata" not in p
    assert "enable_local" not in p
    assert res["results"][0] == {"title": "A", "url": "https://a.com/x", "date": "2024-01-01",
                                 "snippet": "one … two", "extra": ""}


def test_llm_context_safesearch_meta_and_fetch_date_fallback(fake_http):
    reply = _llm_reply(sources={"https://a.com/x": {"title": "A", "site_name": "Alpha",
                                                   "fetched_content_timestamp": 1709251200}})
    fake_http.add("GET", "api.search.brave.com/res/v1/llm/context", reply)
    res = p_brave.brave_search(make_args(query="q", num=3, safesearch="strict", meta=True))
    p = fake_http.calls[0]["params"]
    assert p["safesearch"] == "strict"
    assert p["enable_source_metadata"] == "true"
    assert res["results"][0]["extra"] == "Alpha"
    assert res["results"][0]["date"] == "2024-03-01"


def test_goggles_are_a_list_and_replace_site_operators(fake_http):
    fake_http.add("GET", "api.search.brave.com/res/v1/llm/context", _llm_reply())
    p_brave.brave_search(make_args(query="x", num=3, include=["a.com", "b.com"],
                                   goggles=["https://example.com/g.goggle", "$discard,site=spam.com"]))
    p = fake_http.calls[0]["params"]
    assert p["goggles"] == ["https://example.com/g.goggle", "$discard,site=spam.com"]
    assert "site:" not in p["q"]


def test_goggles_are_capped_at_three(fake_http):
    fake_http.add("GET", "api.search.brave.com/res/v1/llm/context", _llm_reply())
    p_brave.brave_search(make_args(query="x", num=3, goggles=["$a", "$b", "$c", "$d"]))
    assert fake_http.calls[0]["params"]["goggles"] == ["$a", "$b", "$c"]
    assert any("at most 3 goggles" in n for n in core.NOTES)


def test_goggles_on_web_and_news(fake_http):
    fake_http.add("GET", "res/v1/web/search",
                  {"web": {"results": [{"url": "https://a.com/x", "title": "A"}]}})
    fake_http.add("GET", "res/v1/news/search", {"results": [{"url": "https://a.com/y", "title": "B"}]})
    p_brave.brave_search(make_args(query="x", num=3, content="none", include=["a.com"],
                                   goggles=["$discard,site=spam.com"]))
    assert fake_http.calls[0]["params"]["goggles"] == ["$discard,site=spam.com"]
    assert "site:a.com" not in fake_http.calls[0]["params"]["q"]
    p_brave.brave_search(make_args(query="x", num=3, type="news", goggles=["g1", "g2"]))
    assert fake_http.calls[1]["params"]["goggles"] == ["g1", "g2"]
    assert fake_http.calls[1]["headers"]["Api-Version"] == "2023-08-17"


def test_local_recall_headers_and_enable_local(fake_http):
    fake_http.add("GET", "api.search.brave.com/res/v1/llm/context",
                  _llm_reply(grounding={"generic": [], "poi": None, "map": []}))
    with pytest.raises(core.ProviderError):
        p_brave.brave_search(make_args(query="coffee", num=3, lat=37.77, lon=-122.42, city="San Francisco"))
    call = fake_http.calls[0]
    assert call["headers"]["X-Loc-Lat"] == "37.77"
    assert call["headers"]["X-Loc-Long"] == "-122.42"
    assert call["headers"]["X-Loc-City"] == "San Francisco"
    assert call["params"]["enable_local"] == "true"


def test_long_query_switches_web_search_to_post(fake_http):
    fake_http.add("POST", "api.search.brave.com/res/v1/web/search",
                  {"web": {"results": [{"url": "https://site0.example.org/x", "title": "A", "description": "d"}]}})
    hosts = [f"site{i}.example.org" for i in range(90)]
    res = p_brave.brave_search(make_args(query="x", num=5, content="none", include=hosts))
    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert len(call["body"]["q"]) > 1500
    assert call["body"]["count"] == 5
    assert call["body"]["spellcheck"] is False
    assert call["headers"]["Api-Version"] == "2023-10-11"
    assert res["results"][0]["url"] == "https://site0.example.org/x"


def test_web_search_get_when_short(fake_http):
    fake_http.add("GET", "api.search.brave.com/res/v1/web/search",
                  {"web": {"results": [{"url": "https://a.com/x", "title": "A"}]}})
    p_brave.brave_search(make_args(query="x", num=5, content="none"))
    call = fake_http.calls[0]
    assert call["method"] == "GET"
    assert call["params"]["safesearch"] == "moderate"
    assert call["params"]["result_filter"] == "web"


def test_images_request_and_parse(fake_http):
    fake_http.add("GET", "api.search.brave.com/res/v1/images/search", {
        "type": "images", "query": {"original": "cat"},
        "results": [
            {"title": "Pic", "url": "https://a.com/pic-page", "source": "a.com", "page_fetched": "2024-01-01T00:00:00Z",
             "properties": {"url": "https://a.com/pic.jpg", "width": 800, "height": 600},
             "thumbnail": {"src": "https://a.com/thumb.jpg"}}]})
    res = p_brave.brave_search_images(make_args(query="cat", num=4, safesearch="strict"))
    p = fake_http.calls[0]["params"]
    assert fake_http.calls[0]["headers"]["Api-Version"] == "2023-08-09"
    assert p["count"] == 4
    assert p["safesearch"] == "strict"
    assert "offset" not in p
    r = res["results"][0]
    assert r["image_url"] == "https://a.com/pic.jpg"
    assert "800x600" in r["extra"]
    assert r["date"] == "2024-01-01"


def test_images_default_safesearch_is_strict(fake_http):
    fake_http.add("GET", "res/v1/images/search", {"results": [{"title": "Pic", "url": "https://a.com/p"}]})
    p_brave.brave_search_images(make_args(query="cat", num=4))
    assert fake_http.calls[0]["params"]["safesearch"] == "strict"


def test_images_moderate_safesearch_becomes_strict(fake_http):
    fake_http.add("GET", "res/v1/images/search", {"results": [{"title": "Pic", "url": "https://a.com/p"}]})
    p_brave.brave_search_images(make_args(query="cat", num=4, safesearch="moderate"))
    assert fake_http.calls[0]["params"]["safesearch"] == "strict"
    assert any("moderate was sent as strict" in n for n in core.NOTES)


def test_places_request_and_parse(fake_http):
    fake_http.add("GET", "api.search.brave.com/res/v1/local/place_search", {"results": [{
        "id": "loc1", "title": "Cafe", "url": "https://cafe.example", "coordinates": [37.77, -122.42],
        "postal_address": {"displayAddress": "1 Main St, SF"}, "rating": {"ratingValue": 4.5, "reviewCount": 12},
        "contact": {"telephone": "+1 555"}, "price_range": "$$", "categories": ["Cafe"],
        "opening_hours": {"days": [[{"abbr_name": "Mon", "opens": "09:00", "closes": "17:00"}]]},
        "description": "A cafe"}]})
    res = p_brave.brave_places(make_args(query="coffee", num=5, near="San Francisco CA US", units="metric"))
    call = fake_http.calls[0]
    assert call["headers"]["Api-Version"] == "2026-03-04"
    p = call["params"]
    assert p["q"] == "coffee"
    assert p["location"] == "San Francisco CA US"
    assert p["count"] == 5
    assert p["units"] == "metric"
    assert p["spellcheck"] == "false"
    r = res["results"][0]
    assert r["name"] == "Cafe"
    assert r["address"] == "1 Main St, SF"
    assert r["lat"] == 37.77 and r["lon"] == -122.42
    assert r["rating"] == 4.5
    assert r["phone"] == "+1 555"
    assert r["hours"] == "Mon 09:00-17:00"
    assert "12 reviews" in r["extra"]


def test_places_describe_uses_pois_and_descriptions(fake_http):
    fake_http.add("GET", "res/v1/local/place_search", {"results": [{
        "id": "loc1", "title": "Cafe", "coordinates": [37.77, -122.42]}]})
    fake_http.add("GET", "res/v1/local/pois", {"results": [{
        "id": "loc1", "title": "Cafe", "coordinates": [37.77, -122.42],
        "postal_address": {"displayAddress": "1 Main St, SF"}}]})
    fake_http.add("GET", "res/v1/local/descriptions",
                  {"results": [{"id": "loc1", "description": "AI-written description"}]})
    res = p_brave.brave_places(make_args(query="coffee", num=5, describe=True, lat=37.77, lon=-122.42, units="metric"))
    pois = fake_http.calls[1]
    assert pois["params"]["ids"] == ["loc1"]
    assert pois["params"]["units"] == "metric"
    assert pois["headers"]["X-Loc-Lat"] == "37.77"
    assert pois["headers"]["X-Loc-Long"] == "-122.42"
    assert pois["headers"]["Api-Version"] == "2024-06-11"
    assert fake_http.calls[2]["params"]["ids"] == ["loc1"]
    assert res["mode"] == "place-search+pois+descriptions"
    assert res["results"][0]["address"] == "1 Main St, SF"
    assert res["results"][0]["snippet"] == "AI-written description"


def test_places_suggest(fake_http):
    fake_http.add("GET", "res/v1/local/suggest",
                  {"results": [{"name": "Cafe", "kind": "cafe", "address": "1 Main St"}]})
    res = p_brave.brave_places(make_args(query="cafe", num=3, suggest=True, near="SF"))
    call = fake_http.calls[0]
    assert call["params"]["q"] == "cafe"
    assert call["params"]["location"] == "SF"
    assert res["results"][0]["name"] == "Cafe"
    assert res["results"][0]["extra"] == "cafe"


def test_rich_callback_two_step(fake_http):
    fake_http.add("GET", "res/v1/web/search",
                  {"web": {"results": []}, "rich": {"type": "rich", "hint": {"vertical": "weather",
                                                                             "callback_key": "cb123"}}})
    fake_http.add("GET", "res/v1/web/rich", {"results": [{
        "type": "rich", "subtype": "weather",
        "weather": {"current_weather": {"description": "Sunny", "temperature": 21}}}]})
    res = p_brave.brave_rich(make_args(query="weather sf", num=5))
    first = fake_http.calls[0]
    assert first["params"]["enable_rich_callback"] == "1"
    assert "result_filter" not in first["params"]
    assert fake_http.calls[1]["params"]["callback_key"] == "cb123"
    assert fake_http.calls[1]["headers"]["Api-Version"] == "2025-02-20"
    assert res["kind"] == "weather"
    assert res["data"]["current_weather"]["temperature"] == 21
    assert "Sunny" in res["text"]


def test_rich_without_callback_is_empty(fake_http):
    fake_http.add("GET", "res/v1/web/search", {"web": {"results": []}})
    with pytest.raises(core.ProviderError) as ei:
        p_brave.brave_rich(make_args(query="weather sf", num=5))
    assert ei.value.kind == "empty"
    assert any("rich" in n for n in core.NOTES)


def test_api_version_can_float_on_latest(fake_http, monkeypatch):
    monkeypatch.setenv("WS_BRAVE_API_VERSION", "latest")
    fake_http.add("GET", "res/v1/llm/context", _llm_reply())
    p_brave.brave_search(make_args(query="x", num=3))
    assert "Api-Version" not in fake_http.calls[0]["headers"]


def test_city_with_non_latin1_text_is_dropped(fake_http):
    fake_http.add("GET", "res/v1/llm/context", _llm_reply())
    p_brave.brave_search(make_args(query="coffee", num=3, lat=37.77, lon=-122.42, city="東京"))
    call = fake_http.calls[0]
    assert "X-Loc-City" not in call["headers"]
    assert call["headers"]["X-Loc-Lat"] == "37.77"
    assert any("--city" in n and "dropped" in n for n in core.NOTES)


def test_city_control_characters_are_stripped(fake_http):
    fake_http.add("GET", "res/v1/llm/context", _llm_reply())
    p_brave.brave_search(make_args(query="coffee", num=3, city="San\nFrancisco\r"))
    assert fake_http.calls[0]["headers"]["X-Loc-City"] == "SanFrancisco"


def test_answer_uses_last_usage_block(fake_http):
    fake_http.add("POST", "chat/completions", [
        {"choices": [{"delta": {"content": "Answer."}}]},
        {"choices": [{"delta": {"content": '<usage>{"X-Request-Total-Cost": 0.004, "X-Request-Queries": 1, '
                                              '"X-Request-Tokens-In": 10}</usage>'}}]},
        {"choices": [{"delta": {"content": '<usage>{"X-Request-Total-Cost": 0.012, "X-Request-Queries": 3, '
                                              '"X-Request-Tokens-In": 30}</usage>'}}]},
    ])
    res = p_brave.brave_answer(make_args(question="q", timeout=5))
    assert res["answer"] == "Answer."
    assert any("$0.0120" in n and "3 searches" in n and "30 tokens in" in n for n in core.NOTES)


def _sparse_args(**kw):
    """make_args without the optional fields, as a hand-built Namespace in another caller would be."""
    a = make_args(**kw)
    for k in ("country", "timeout", "include", "exclude", "language", "near", "lat", "lon",
              "safesearch", "units", "describe", "suggest", "deep"):
        if hasattr(a, k):
            delattr(a, k)
    return a


def test_adapters_read_optional_fields_with_getattr(fake_http):
    fake_http.add("GET", "res/v1/images/search", {"results": [{"title": "Pic", "url": "https://a.com/p"}]})
    fake_http.add("GET", "res/v1/local/place_search", {"results": [{"title": "Cafe"}]})
    fake_http.add("GET", "res/v1/web/search", {"rich": {"hint": {"vertical": "weather", "callback_key": "k"}}})
    fake_http.add("GET", "res/v1/web/rich", {"results": [{"subtype": "weather", "weather": {}}]})
    assert p_brave.brave_search_images(_sparse_args(query="cat", num=2))["results"]
    assert p_brave.brave_places(_sparse_args(query="coffee", num=2))["results"]
    assert p_brave.brave_rich(_sparse_args(query="weather sf", num=2))["kind"] == "weather"


def test_caps_keys_are_kept():
    assert set(p_brave.CAPS) >= {"search", "answer", "research", "search_images", "places", "rich"}
