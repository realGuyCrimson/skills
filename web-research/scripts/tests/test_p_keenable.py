import datetime as dt

import pytest

from wscore import core, p_keenable
from wscore.testing import make_args


@pytest.fixture(autouse=True)
def _reset():
    core.NOTES.clear()
    old = p_keenable._LAST_BALANCE
    p_keenable._LAST_BALANCE = ""
    yield
    p_keenable._LAST_BALANCE = old
    core.NOTES.clear()


def _page(url, text="x" * 900):
    return {"url": url, "title": url, "content": text}


def test_search_sends_new_fields_and_parses(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", {
        "mode": "pro",
        "results": [
            {"title": "A", "url": "https://a.com/1", "snippet": "s", "published_at": "2026-01-02T00:00:00Z"},
            {"title": "P", "url": "https://pinterest.com/x", "snippet": "p"},
        ],
        "warning": "query was a URL",
        "warnings": [{"code": "deprecated_parameter", "path": "/safety_mode", "message": "send moderation"}],
        "usage": {"sku": "search.pro", "balance": {"amount_decimal": "396.48", "currency": "usd"}},
    })
    when = dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)
    res = p_keenable.keenable_search(make_args(
        query="q", num=5, include=["un.org"], exclude=["pinterest.com", ".gov"],
        objective="goal " * 300, moderation="strict", no_cards=True, session_id="run-1",
        since=when, until=when, as_of=when))
    call = fake_http.calls[0]
    body = call["body"]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.keenable.ai/v1/search"
    assert body["max_results"] == 5  # exact --num: no client-side over-fetch
    assert body["exclude_domains"] == ["pinterest.com", ".gov"]
    assert body["objective"] == ("goal " * 300)[:1000]
    assert body["moderation"] == "strict"
    assert body["disable_cards"] is True
    assert body["session_id"] == "run-1"
    assert body["site"] == "un.org"
    assert body["published_after"].startswith("2026-03-01")
    assert body["published_before"].startswith("2026-03-01")
    assert body["query_time"].startswith("2026-03-01")
    assert "safety_mode" not in body
    # the API owns the filter now: a result on an excluded host is not dropped client-side
    assert [r["url"] for r in res["results"]] == ["https://a.com/1", "https://pinterest.com/x"]
    assert any("send moderation" in n for n in core.NOTES)
    assert any("query was a URL" in n for n in core.NOTES)
    assert p_keenable._LAST_BALANCE == "396.48"


def test_search_multiple_includes_use_site_or_operators(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", {"mode": "pro", "results": [
        {"title": "A", "url": "https://un.org/1", "snippet": "s"},
        {"title": "B", "url": "https://wikipedia.org/1", "snippet": "s"}]})
    p_keenable.keenable_search(make_args(query="climate treaty", num=4,
                                         include=["un.org", "wikipedia.org"],
                                         exclude=["pinterest.com"]))
    body = fake_http.calls[0]["body"]
    assert body["query"] == "climate treaty site:un.org OR site:wikipedia.org"
    assert "site" not in body
    assert body["exclude_domains"] == ["pinterest.com"]
    assert core.NOTES == []


def test_search_single_include_keeps_site_field(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", {"mode": "pro", "results": [
        {"title": "A", "url": "https://un.org/1", "snippet": "s"}]})
    p_keenable.keenable_search(make_args(query="climate treaty", num=4, include=["un.org"]))
    body = fake_http.calls[0]["body"]
    assert body["site"] == "un.org"
    assert body["query"] == "climate treaty"
    assert "site:" not in body["query"]
    assert core.NOTES == []


def test_search_omits_optional_fields(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", {"mode": "pro", "results": [
        {"title": "A", "url": "https://a.com/1", "snippet": "s"}]})
    p_keenable.keenable_search(make_args(query="q", num=4))
    body = fake_http.calls[0]["body"]
    for key in ("exclude_domains", "objective", "moderation", "disable_cards", "session_id", "site"):
        assert key not in body
    assert body["max_results"] == 4


def test_search_keyed_mode_has_no_keyless_suffix(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", {"mode": "pro", "results": [
        {"title": "A", "url": "https://a.com/1", "snippet": "s"}]})
    res = p_keenable.keenable_search(make_args(query="q", num=2))
    assert res["mode"] == "pro"


def test_search_normalizes_exclude_domains(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", {"mode": "pro", "results": [
        {"title": "A", "url": "https://a.com/1", "snippet": "s"}]})
    p_keenable.keenable_search(make_args(query="q", num=3, exclude=[
        "pinterest.com", "reddit.com/r/foo", "*.x.com", "gov", "*.gov", ".co.uk"]))
    body = fake_http.calls[0]["body"]
    assert body["exclude_domains"] == ["pinterest.com", "x.com", ".gov", ".co.uk"]
    notes = " ".join(core.NOTES)
    assert "dropped --exclude entries" in notes
    assert "reddit.com/r/foo" in notes
    assert "*.x.com -> x.com" in notes


def test_search_drops_exclude_entirely_when_every_entry_is_invalid(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", {"mode": "pro", "results": [
        {"title": "A", "url": "https://a.com/1", "snippet": "s"}]})
    p_keenable.keenable_search(make_args(query="q", num=3, exclude=["a.com/b", "gov", "*.", "bad host"]))
    assert "exclude_domains" not in fake_http.calls[0]["body"]
    assert any("dropped --exclude entries" in n for n in core.NOTES)


def test_search_until_keeps_the_named_day(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", {"mode": "pro", "results": [
        {"title": "A", "url": "https://a.com/1", "snippet": "s"}]})
    p_keenable.keenable_search(make_args(
        query="q", num=2, until=dt.datetime(2026, 12, 12, tzinfo=dt.timezone.utc)))
    assert fake_http.calls[0]["body"]["published_before"] == "2026-12-12"
    p_keenable.keenable_search(make_args(
        query="q", num=2, until=dt.datetime(2026, 12, 12, 12, tzinfo=dt.timezone.utc)))
    assert fake_http.calls[1]["body"]["published_before"] == "2026-12-12T12:00:00Z"


def test_search_until_raw_distinguishes_a_bare_date_from_midnight(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", {"mode": "pro", "results": [
        {"title": "A", "url": "https://a.com/1", "snippet": "s"}]})
    midnight = dt.datetime(2026, 12, 12, tzinfo=dt.timezone.utc)
    p_keenable.keenable_search(make_args(
        query="q", num=2, until=midnight, until_raw="2026-12-12"))
    assert fake_http.calls[0]["body"]["published_before"] == "2026-12-12"
    p_keenable.keenable_search(make_args(
        query="q", num=2, until=midnight, until_raw="2026-12-12T00:00:00Z"))
    assert fake_http.calls[1]["body"]["published_before"] == "2026-12-12T00:00:00Z"
    p_keenable.keenable_search(make_args(
        query="q", num=2, until=midnight, until_raw=" 2026-12-12 "))
    assert fake_http.calls[2]["body"]["published_before"] == "2026-12-12"


def test_search_reports_keyless_mode_after_auth_fallback(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search/public", {"mode": "pro", "results": [
        {"title": "A", "url": "https://a.com/1", "snippet": "s"}]})
    fake_http.add("POST", "api.keenable.ai/v1/search",
                  core.ProviderError("auth", "invalid_api_key", 401))
    res = p_keenable.keenable_search(make_args(query="q", num=3))
    assert fake_http.calls[0]["url"] == "https://api.keenable.ai/v1/search"
    assert fake_http.calls[1]["url"] == "https://api.keenable.ai/v1/search/public"
    assert res["mode"] == "pro, keyless"
    assert not core.paused("keenable")


def test_fetch_is_post_with_retrieval_and_prompt(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [
        {"url": "https://x.com/f", "title": "T", "content": "the answer"}]})
    res = p_keenable.keenable_fetch("https://x.com/f", make_args(fresh=True, question="what?", session_id="s1"))
    call = fake_http.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.keenable.ai/v1/fetch"
    assert call["params"] == {}
    assert call["body"] == {"urls": ["https://x.com/f"],
                            "content": {"max_chars": 200000, "prompt": "what?"},
                            "retrieval": {"max_age_hours": 0}}
    assert call["headers"]["X-Keenable-Session-Id"] == "s1"
    assert res["content"] == ""
    assert res["answer"] == "the answer"


def test_fetch_offline_is_stored_only(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [_page("https://x.com/f")]})
    p_keenable.keenable_fetch("https://x.com/f", make_args(offline=True))
    assert fake_http.calls[0]["body"]["retrieval"] == {"max_age_hours": -1}
    assert not any("stale" in n for n in core.NOTES)  # the reply did not mark the page stale


def test_fetch_honours_explicit_max_age(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [
        dict(_page("https://x.com/f"), stale=True)]})
    p_keenable.keenable_fetch("https://x.com/f", make_args(max_age_hours=24))
    assert fake_http.calls[0]["body"]["retrieval"] == {"max_age_hours": 24}
    assert any("stale" in n for n in core.NOTES)


def test_fetch_clamps_max_age_hours_to_api_bounds(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [_page("https://x.com/f")]})
    p_keenable.keenable_fetch("https://x.com/f", make_args(max_age_hours=900))
    assert fake_http.calls[-1]["body"]["retrieval"] == {"max_age_hours": 720}
    assert any("900" in n for n in core.NOTES)
    core.NOTES.clear()
    p_keenable.keenable_fetch("https://x.com/f", make_args(max_age_hours=-0.5))
    assert fake_http.calls[-1]["body"]["retrieval"] == {"max_age_hours": 0}
    assert any("-0.5" in n for n in core.NOTES)
    core.NOTES.clear()
    p_keenable.keenable_fetch("https://x.com/f", make_args(max_age_hours=-2))
    assert fake_http.calls[-1]["body"]["retrieval"] == {"max_age_hours": -1}
    core.NOTES.clear()
    p_keenable.keenable_fetch("https://x.com/f", make_args(max_age_hours=0.5))
    assert fake_http.calls[-1]["body"]["retrieval"] == {"max_age_hours": 0.5}
    assert core.NOTES == []


def test_fetch_page_error_maps_to_provider_error(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [
        {"url": "https://x.com/f", "error": {"status": 403, "code": "target_blocked", "message": "blocked"}}]})
    with pytest.raises(core.ProviderError) as err:
        p_keenable.keenable_fetch("https://x.com/f", make_args())
    assert err.value.kind == "blocked"
    assert err.value.status == 403


def test_fetch_not_stored_is_empty(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [
        {"url": "https://x.com/f", "error": {"status": 404, "code": "not_stored", "message": "no copy"}}]})
    with pytest.raises(core.ProviderError) as err:
        p_keenable.keenable_fetch("https://x.com/f", make_args(offline=True))
    assert err.value.kind == "empty"


def _urls(n):
    return [f"https://e.com/{i}" for i in range(n)]


def test_fetch_many_batches_ten_keyless(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "KEENABLE_API_KEY", "")
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)

    def reply(call):
        return {"results": [_page(u) for u in call["body"]["urls"]]}

    fake_http.add("POST", "api.keenable.ai/v1/fetch/public", reply)
    urls = _urls(12)
    out = p_keenable.keenable_fetch_many(urls, make_args())
    assert len(fake_http.calls) == 2
    assert fake_http.calls[0]["url"] == "https://api.keenable.ai/v1/fetch/public"
    assert fake_http.calls[0]["body"]["urls"] == urls[:10]
    assert fake_http.calls[1]["body"]["urls"] == urls[10:]
    assert fake_http.calls[0]["headers"]["X-Keenable-Title"] == core.KEENABLE_APP_TITLE
    assert [o["url"] for o in out] == urls
    assert all(o.get("content") == "x" * 900 for o in out)


def test_fetch_many_batches_ten_keyed(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch",
                  lambda call: {"results": [_page(u) for u in call["body"]["urls"]]})
    out = p_keenable.keenable_fetch_many(_urls(11), make_args())
    assert len(fake_http.calls) == 2
    assert fake_http.calls[0]["url"] == "https://api.keenable.ai/v1/fetch"
    assert len(fake_http.calls[0]["body"]["urls"]) == 10
    assert len(fake_http.calls[1]["body"]["urls"]) == 1
    assert len(out) == 11


def test_fetch_many_dedupes_within_a_call_and_keeps_per_url_errors(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [
        _page("https://e.com/1"),
        {"url": "https://e.com/2", "error": {"status": 403, "code": "target_blocked", "message": "no"}},
    ]})
    out = p_keenable.keenable_fetch_many(["https://e.com/1", "https://e.com/1", "https://e.com/2"], make_args())
    assert fake_http.calls[0]["body"]["urls"] == ["https://e.com/1", "https://e.com/2"]
    assert [o["url"] for o in out] == ["https://e.com/1", "https://e.com/1", "https://e.com/2"]
    assert out[2]["error"]["kind"] == "blocked"


def test_402_falls_back_keyless_and_names_the_balance(fake_http, monkeypatch):
    monkeypatch.setattr(p_keenable, "_LAST_BALANCE", "396.48")
    fake_http.add("POST", "api.keenable.ai/v1/fetch/public", {"results": [_page("https://x.com/f")]})
    fake_http.add("POST", "api.keenable.ai/v1/fetch",
                  core.ProviderError("exhausted", "insufficient_credits", 402))
    res = p_keenable.keenable_fetch("https://x.com/f", make_args())
    assert len(fake_http.calls) == 2
    assert fake_http.calls[1]["url"] == "https://api.keenable.ai/v1/fetch/public"
    assert any("396.48" in n for n in core.NOTES)
    assert core.paused("keenable")
    assert res["content"] == "x" * 900


def test_402_without_keyless_still_names_the_balance(fake_http, monkeypatch):
    monkeypatch.setattr(p_keenable, "_LAST_BALANCE", "396.48")
    monkeypatch.setitem(core.ENV, "WS_KEENABLE_KEYLESS", "0")
    fake_http.add("POST", "api.keenable.ai/v1/fetch",
                  core.ProviderError("exhausted", "insufficient_credits", 402))
    with pytest.raises(core.ProviderError) as err:
        p_keenable.keenable_fetch("https://x.com/f", make_args())
    assert err.value.kind == "exhausted"
    assert "396.48" in err.value.msg


def test_usage_reads_billing_and_usage(fake_http):
    fake_http.add("GET", "api.keenable.ai/v1/billing", {
        "account": {"balance": {"available": {"amount": 396.48, "amount_decimal": "396.48", "currency": "usd"}},
                    "as_of": "2026-12-12T00:00:00Z"},
        "prices": [
            {"sku": "search.pro", "unit": "search", "unit_price": {"amount_decimal": "0.004"}, "source": "list"},
            {"sku": "fetch", "unit": "page", "unit_price": {"amount_decimal": "0.004"}, "source": "list"},
        ],
    })
    fake_http.add("GET", "api.keenable.ai/v1/usage",
                  {"days": 30, "keys": [{"total": 150}, {"total": 3}]})
    lines = p_keenable.usage()
    assert "keenable balance: $396.48 usd as of 2026-12-12T00:00:00Z" in lines
    assert "keenable credits remaining: 99120 (1 credit = $0.004)" in lines
    assert any(line.startswith("keenable plan: list prices") for line in lines)
    assert "keenable usage: 153 requests in the last 30 days" in lines
    billing_call, usage_call = fake_http.calls
    assert billing_call["method"] == "GET"
    assert billing_call["url"] == "https://api.keenable.ai/v1/billing"
    assert usage_call["url"] == "https://api.keenable.ai/v1/usage"
    assert usage_call["params"] == {"days": 30}
    assert p_keenable._LAST_BALANCE == "396.48"


def test_usage_reports_contract_plan(fake_http):
    fake_http.add("GET", "api.keenable.ai/v1/billing", {
        "account": None,
        "prices": [{"sku": "search.realtime", "unit": "search",
                    "unit_price": {"amount_decimal": "0.002"}, "source": "contract"}],
    })
    fake_http.add("GET", "api.keenable.ai/v1/usage", {"days": 30, "keys": []})
    lines = p_keenable.usage()
    assert "keenable plan: contract prices for search.realtime (search.realtime $0.002/search)" in lines


def test_usage_without_key_is_empty(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "KEENABLE_API_KEY", "")
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    assert p_keenable.usage() == []
    assert fake_http.calls == []
