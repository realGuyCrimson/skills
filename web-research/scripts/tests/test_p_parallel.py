import datetime as dt

import pytest

from wscore import core, p_parallel
from wscore.core import ProviderError
from wscore.testing import make_args


@pytest.fixture(autouse=True)
def _clear_notes():
    core.NOTES.clear()
    yield
    core.NOTES.clear()


def _notes() -> str:
    return " | ".join(core.NOTES)


def _search_reply():
    return {"results": [{"url": "https://a.com/x", "title": "A", "publish_date": "2026-01-02",
                         "excerpts": ["hello"]}]}


# --- source policy (A7) --------------------------------------------------------------------------------------


def test_search_policy_drops_invalid_and_resolves_overlap(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/search", _search_reply())
    res = p_parallel.parallel_search(make_args(
        query="x", num=3, include=["example.com", "example.com:443", "*.org", "a.com/blog", "example.com"],
        exclude=["example.com"]))
    policy = fake_http.calls[0]["body"]["advanced_settings"]["source_policy"]
    assert policy["include_domains"] == ["a.com/blog"]
    assert policy["exclude_domains"] == ["example.com"]
    assert "not an error" in _notes()
    assert "dropped include entry 'example.com:443' (ports are not allowed)" in _notes()
    assert res["results"][0]["url"] == "https://a.com/x"


def test_search_policy_caps_two_hundred_entries(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/search", _search_reply())
    p_parallel.parallel_search(make_args(query="x", include=[f"d{i}.com" for i in range(250)]))
    policy = fake_http.calls[0]["body"]["advanced_settings"]["source_policy"]
    assert len(policy["include_domains"]) == 200
    assert "exclude_domains" not in policy
    assert "dropped 50" in _notes()


def test_search_refuses_when_all_includes_are_excluded(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_search(make_args(query="x", include=["a.com"], exclude=["a.com"]))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_search_refuses_when_only_include_is_invalid(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_search(make_args(query="x", include=["a.com:8080"]))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_search_policy_path_filter_switches_turbo_to_fast(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/search", _search_reply())
    p_parallel.parallel_search(make_args(query="x", fast=True, include=["a.com/blog"]))
    body = fake_http.calls[0]["body"]
    assert body["mode"] == "fast"
    assert body["advanced_settings"]["source_policy"]["include_domains"] == ["a.com/blog"]
    assert "switched to fast" in _notes()


def test_search_turbo_keeps_plain_domains(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/search", _search_reply())
    p_parallel.parallel_search(make_args(query="x", fast=True, include=["a.com", "*.a.com", ".gov"]))
    body = fake_http.calls[0]["body"]
    assert body["mode"] == "turbo"
    assert body["advanced_settings"]["source_policy"]["include_domains"] == ["a.com", "*.a.com", ".gov"]


# --- Lookback as_of (A5) -------------------------------------------------------------------------------------


def test_search_drops_invalid_country(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/search", _search_reply())
    p_parallel.parallel_search(make_args(query="x", country="Britain"))
    assert "location" not in fake_http.calls[0]["body"]["advanced_settings"]
    assert "dropped country 'Britain'" in _notes()


def test_search_lookback_as_of(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/search", _search_reply())
    when = dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)
    p_parallel.parallel_search(make_args(query="x", num=3, as_of=when, since=None))
    adv = fake_http.calls[0]["body"]["advanced_settings"]
    assert adv["fetch_policy"] == {"as_of": "2026-03-01T00:00:00Z"}


def test_search_as_of_cap_is_capped(fake_http):
    assert p_parallel.CAPS["search_as_of"] is p_parallel.parallel_search


def test_search_without_as_of_sends_no_fetch_policy(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/search", _search_reply())
    p_parallel.parallel_search(make_args(query="x", num=3))
    assert "fetch_policy" not in fake_http.calls[0]["body"]["advanced_settings"]


def test_search_lookback_entitlement_is_unsupported(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/search",
                  core.ProviderError("forbidden", "Lookback is not enabled for this organization", 403))
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_search(make_args(query="x", as_of=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)))
    assert e.value.kind == "unsupported"


def test_search_lookback_keeps_auth_and_exhausted_errors(fake_http):
    when = dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)
    fake_http.add("POST", "api.parallel.ai/v1/search", core.ProviderError("auth", "invalid api key", 401), once=True)
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_search(make_args(query="x", as_of=when))
    assert e.value.kind == "auth"
    fake_http.add("POST", "api.parallel.ai/v1/search", core.ProviderError("exhausted", "out of credits", 403))
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_search(make_args(query="x", as_of=when))
    assert e.value.kind == "exhausted"


def test_search_as_of_does_not_disguise_unrelated_errors(fake_http):
    when = dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)
    fake_http.add("POST", "api.parallel.ai/v1/search",
                  core.ProviderError("http", "HTTP 422: model not available", 422))
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_search(make_args(query="x", as_of=when))
    assert e.value.kind == "http"


def test_fetch_lookback_as_of_and_acquired_at(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com/x", "title": "A", "full_content": "x" * 900,
        "acquired_at": "2026-03-27T00:00:00Z"}], "errors": []})
    when = dt.datetime(2026, 3, 31, tzinfo=dt.timezone.utc)
    res = p_parallel.parallel_fetch("https://a.com/x", make_args(as_of=when, question=None))
    assert fake_http.calls[0]["body"]["advanced_settings"]["fetch_policy"] == {"as_of": "2026-03-31T00:00:00Z"}
    assert res["acquired_at"] == "2026-03-27T00:00:00Z"


def test_fetch_lookback_error_is_unsupported(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/extract",
                  core.ProviderError("http", "HTTP 422: lookback access required", 422))
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_fetch("https://a.com/x", make_args(as_of=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)))
    assert e.value.kind == "unsupported"


# --- Extract advanced mode (P3) -------------------------------------------------------------------------------


def test_fetch_advanced_sends_mode_objective_timeout_price_final_url_and_warnings(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com/x", "final_url": "https://a.com/y", "title": "A",
        "full_content": "x" * 900}], "errors": [], "warnings": [
        {"type": "warning", "message": "Requested content not found. Output may be incomplete.",
         "detail": {"urls": ["https://a.com/x"]}}]})
    res = p_parallel.parallel_fetch("https://a.com/x", make_args(advanced=True, question=None))
    call = fake_http.calls[0]
    assert call["body"]["mode"] == "advanced"
    assert call["body"]["objective"]
    assert call["body"]["advanced_settings"]["full_content"] is True
    assert call["timeout"] >= 300
    assert res["final_url"] == "https://a.com/y"
    assert "Requested content not found" in _notes()
    assert "$5 per 1,000 URLs" in _notes()


def test_fetch_advanced_uses_question_as_objective_and_returns_passages(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com/x", "title": "A", "excerpts": ["price is $10"]}], "errors": []})
    res = p_parallel.parallel_fetch("https://a.com/x", make_args(advanced=True, question="What is the price?"))
    body = fake_http.calls[0]["body"]
    assert body["mode"] == "advanced"
    assert body["objective"] == "What is the price?"
    assert "full_content" not in body.get("advanced_settings", {})
    assert fake_http.calls[0]["timeout"] >= 300
    assert res["passages"] == ["price is $10"]


def test_fetch_advanced_respects_explicit_timeout(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com/x", "title": "A", "full_content": "x" * 900}], "errors": []})
    p_parallel.parallel_fetch("https://a.com/x", make_args(advanced=True, timeout=450))
    assert fake_http.calls[0]["timeout"] == 510


def test_fetch_advanced_default_client_timeout_is_600(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com/x", "title": "A", "full_content": "x" * 900}], "errors": []})
    p_parallel.parallel_fetch("https://a.com/x", make_args(advanced=True, timeout=None))
    assert fake_http.calls[0]["timeout"] == 600


def test_fetch_advanced_client_timeout_exceeds_server_fetch_policy_by_60s(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com/x", "title": "A", "full_content": "x" * 900}], "errors": []})
    p_parallel.parallel_fetch("https://a.com/x", make_args(advanced=True, timeout=450, fresh=True))
    call = fake_http.calls[0]
    server = call["body"]["advanced_settings"]["fetch_policy"]["timeout_seconds"]
    assert server == 450
    assert call["timeout"] >= server + 60


def test_search_tolerates_malformed_warnings(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/search",
                  {"results": [{"url": "https://a.com/x", "title": "A"}], "warnings": "not a list"}, once=True)
    res = p_parallel.parallel_search(make_args(query="x", num=3))
    assert res["results"][0]["url"] == "https://a.com/x"
    fake_http.add("POST", "api.parallel.ai/v1/search",
                  {"results": [{"url": "https://a.com/x", "title": "A"}],
                   "warnings": [None, "text", 42, {"message": "real warning"}]})
    core.NOTES.clear()
    p_parallel.parallel_search(make_args(query="x", num=3))
    assert any("real warning" in n for n in core.NOTES)


def test_extract_tolerates_malformed_warnings_and_detail_urls(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com/x", "title": "A", "full_content": "x" * 900}], "errors": [],
        "warnings": [None, "text", 42, {"message": "bad urls", "detail": {"urls": "https://a.com/x"}},
                     {"message": "bad detail", "detail": "oops"}]}, once=True)
    res = p_parallel.parallel_fetch("https://a.com/x", make_args(question=None))
    assert res["url"] == "https://a.com/x"
    assert any("bad urls" in n for n in core.NOTES)
    assert any("bad detail" in n for n in core.NOTES)
    fake_http.add("POST", "api.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com/x", "title": "A", "full_content": "x" * 900}], "errors": [],
        "warnings": "not a list"})
    core.NOTES.clear()
    p_parallel.parallel_fetch("https://a.com/x", make_args(question=None))
    assert core.NOTES == []


def test_fetch_advanced_rejected_on_eu(fake_http, monkeypatch):
    monkeypatch.setenv("WS_EU", "1")
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_fetch("https://a.com/x", make_args(advanced=True))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_fetch_without_advanced_keeps_fast_default(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com/x", "title": "A", "full_content": "x" * 900}], "errors": []})
    p_parallel.parallel_fetch("https://a.com/x", make_args(question=None))
    call = fake_http.calls[0]
    assert "mode" not in call["body"]
    assert call["timeout"] == 100


# --- Images (A8) ---------------------------------------------------------------------------------------------


def test_images_request_and_parse(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/images/search", {"results": [{
        "title": "Golden Gate Bridge at sunset", "image_url": "https://x.com/a.jpg",
        "source_page_url": "https://x.com/page", "width": 1920, "height": 1080}]})
    res = p_parallel.parallel_images(make_args(query="golden gate sunset", num=5,
                                               objective="photos at sunset", alt_query=["gg bridge photo"]))
    body = fake_http.calls[0]["body"]
    assert body == {"search_queries": ["golden gate sunset", "gg bridge photo"],
                    "objective": "photos at sunset", "mode": "advanced",
                    "advanced_settings": {"max_results": 5}}
    assert res["mode"] == "advanced"
    assert res["results"][0] == {"title": "Golden Gate Bridge at sunset", "url": "https://x.com/page", "date": "",
                                 "snippet": "", "image_url": "https://x.com/a.jpg", "extra": "1920×1080"}


def test_images_needs_a_query(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_images(make_args(query=""))
    assert e.value.kind == "unsupported"


# --- Shopping (A1) -------------------------------------------------------------------------------------------


def test_shopping_request_and_parse(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/shopping/search", {"results": [{
        "url": "https://store.com/p", "title": "Sony WH-1000XM5", "merchant": "store.com", "brand": "Sony",
        "description": "Noise-canceling headphones", "price": 270.99, "currency": "USD", "rating": 4.7,
        "image_url": "https://store.com/i.jpg", "condition": "used", "availability": "in_stock", "offers": []}]})
    res = p_parallel.parallel_shopping(make_args(query="Sony WH-1000XM5", num=10, min_price=100, max_price=300,
                                                 condition="used", country="gb", objective="for flights",
                                                 alt_query=["sony headphones"]))
    body = fake_http.calls[0]["body"]
    assert body == {"search_queries": ["Sony WH-1000XM5", "sony headphones"], "objective": "for flights",
                    "min_price": 100, "max_price": 300, "condition": "used",
                    "advanced_settings": {"max_results": 10, "location": "gb"}}
    r = res["results"][0]
    assert (r["price"], r["currency"], r["merchant"]) == (270.99, "USD", "store.com")
    assert r["snippet"] == "Noise-canceling headphones"


def test_shopping_rejects_bad_price_range_without_a_call(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_shopping(make_args(query="x", min_price=300, max_price=100))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


# --- Flights (A2) --------------------------------------------------------------------------------------------


def test_flights_request_and_parse(fake_http):
    depart = (dt.date.today() + dt.timedelta(days=60)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=67)).isoformat()
    fake_http.add("POST", "api.parallel.ai/v1/flights/search", {"results": [{
        "url": "https://aa.com/book", "price": 169.4,
        "outbound": {"departure_airport": "SFO", "departure_time": f"{depart} 22:38",
                     "arrival_airport": "JFK", "arrival_time": f"{depart} 07:00",
                     "duration_minutes": 322, "stops": 0,
                     "segments": [{"airline": "American", "flight_number": "AA 276"}], "layovers": []}}]})
    res = p_parallel.parallel_flights(make_args(origin="SFO,OAK", destination="NYC", depart=depart,
                                                return_date=ret, passengers=2, cabin="business", num=5,
                                                max_stops=0, sort="price", airlines="UA,DL"))
    body = fake_http.calls[0]["body"]
    assert body == {"origins": ["SFO", "OAK"], "destinations": ["NYC"], "departure_date": depart,
                    "return_date": ret, "adults": 2, "cabin": "business", "max_stops": 0,
                    "sort": "price", "include_airlines": ["UA", "DL"],
                    "advanced_settings": {"max_results": 5}}
    r = res["results"][0]
    assert r["summary"] == f"AA 276: SFO {depart} 22:38 → JFK {depart} 07:00"
    assert (r["price"], r["currency"], r["airline"], r["stops"], r["duration"]) == (169.4, "USD", "American", 0, 322)
    assert "deprecated" in _notes()


def test_flights_single_origin_destination_uses_new_fields(fake_http):
    depart = (dt.date.today() + dt.timedelta(days=60)).isoformat()
    fake_http.add("POST", "api.parallel.ai/v1/flights/search", {"results": [{
        "url": "https://aa.com/book", "price": 100, "outbound": {"segments": []}}]})
    p_parallel.parallel_flights(make_args(origin="sfo", destination="jfk", depart=depart))
    body = fake_http.calls[0]["body"]
    assert body["origin"] == "SFO"
    assert body["destination"] == "JFK"
    assert "origins" not in body and "destinations" not in body
    assert "deprecated" not in _notes()


def test_flights_rejects_overlapping_airports(fake_http):
    depart = (dt.date.today() + dt.timedelta(days=60)).isoformat()
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_flights(make_args(origin="SFO", destination="SFO,NYC", depart=depart))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_flights_rejects_past_departure(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_flights(make_args(origin="SFO", destination="JFK", depart="2020-01-01"))
    assert e.value.kind == "unsupported"


def test_flights_normalises_compact_dates(fake_http):
    depart_d = dt.date.today() + dt.timedelta(days=60)
    ret_d = depart_d + dt.timedelta(days=7)
    fake_http.add("POST", "api.parallel.ai/v1/flights/search", {"results": [{
        "url": "https://aa.com/book", "price": 100, "outbound": {"segments": []}}]})
    p_parallel.parallel_flights(make_args(origin="SFO", destination="JFK",
                                          depart=depart_d.strftime("%Y%m%d"),
                                          return_date=ret_d.strftime("%Y%m%d")))
    body = fake_http.calls[0]["body"]
    assert body["departure_date"] == depart_d.isoformat()
    assert body["return_date"] == ret_d.isoformat()


def test_flights_rejects_bad_max_price_and_stops(fake_http):
    depart = (dt.date.today() + dt.timedelta(days=60)).isoformat()
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_flights(make_args(origin="SFO", destination="JFK", depart=depart, max_price="abc"))
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_flights(make_args(origin="SFO", destination="JFK", depart=depart, max_stops="abc"))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_flights_notes_truncated_airline_list(fake_http):
    depart = (dt.date.today() + dt.timedelta(days=60)).isoformat()
    fake_http.add("POST", "api.parallel.ai/v1/flights/search", {"results": [{
        "url": "https://aa.com/book", "price": 100, "outbound": {"segments": []}}]})
    codes = ["AA", "DL", "UA", "B6", "WN", "AS", "NK", "F9", "HA", "G4", "SY"]
    p_parallel.parallel_flights(make_args(origin="SFO", destination="JFK", depart=depart, airlines=",".join(codes)))
    assert fake_http.calls[0]["body"]["include_airlines"] == codes[:10]
    assert "dropped SY" in _notes()


# --- Places (A3) ---------------------------------------------------------------------------------------------


def test_places_near_request_and_parse(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/places/search", {"results": [{
        "url": "https://museum.org", "name": "The Fitzwilliam Museum", "address": "Trumpington St",
        "phone": "+44 1223 332900", "latitude": 52.2, "longitude": 0.11, "distance_km": 1.37,
        "rating": "excellent", "opening_hours": {"monday": []}, "open_now": False,
        "description": "The University museum."}]})
    res = p_parallel.parallel_places(make_args(query="museums", near="Cambridge", country="GB", num=5, fast=True))
    body = fake_http.calls[0]["body"]
    assert body == {"query": "museums", "location": {"near": "Cambridge", "country_code": "GB"}, "mode": "fast",
                    "advanced_settings": {"max_results": 5}}
    r = res["results"][0]
    assert (r["name"], r["lat"], r["rating"], r["extra"]) == ("The Fitzwilliam Museum", 52.2, "excellent", "1.37 km · closed")
    assert r["hours"] == {"monday": []}


def test_places_lat_lon_request(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/places/search", {"results": [{"name": "P", "url": "https://p.com"}]})
    p_parallel.parallel_places(make_args(query="coffee", near=None, lat=37.78, lon=-122.4))
    body = fake_http.calls[0]["body"]
    assert body["location"] == {"latitude": 37.78, "longitude": -122.4}


def test_places_needs_a_location(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_places(make_args(query="coffee", near=None, lat=None, lon=None))
    assert e.value.kind == "unsupported"


def test_places_rejects_bad_coordinates_and_distance(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_places(make_args(query="coffee", near=None, lat="abc", lon=1.0))
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_places(make_args(query="coffee", near="Cambridge", max_distance="far"))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


def test_places_accepts_numeric_string_coordinates(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/places/search", {"results": [{"name": "P", "url": "https://p.com"}]})
    p_parallel.parallel_places(make_args(query="coffee", near=None, lat="37.78", lon="-122.4"))
    assert fake_http.calls[0]["body"]["location"] == {"latitude": 37.78, "longitude": -122.4}


# --- Hotels (A4) ---------------------------------------------------------------------------------------------


def test_hotels_request_and_parse(fake_http):
    ci = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    co = (dt.date.today() + dt.timedelta(days=33)).isoformat()
    fake_http.add("POST", "api.parallel.ai/v1/hotels/search", {"results": [{
        "url": "https://hotel.com", "name": "Axiom Hotel", "address": "28 Cyril Magnin Street",
        "price_per_night": 184.29, "currency": "USD", "rating": "great", "hotel_class": 4,
        "amenities": ["Free Wi-Fi", "Bar"], "offers": []}]})
    res = p_parallel.parallel_hotels(make_args(place="Union Square, San Francisco", country="US",
                                               checkin=ci, checkout=co, guests=2, num=5,
                                               property_type="hotel", free_cancellation=True, sort="price"))
    body = fake_http.calls[0]["body"]
    assert body == {"location": {"near": "Union Square, San Francisco", "country_code": "US"},
                    "check_in_date": ci, "check_out_date": co, "adults": 2, "property_types": ["hotel"],
                    "free_cancellation": True, "sort": "price", "advanced_settings": {"max_results": 5}}
    r = res["results"][0]
    assert (r["price"], r["currency"], r["rating"], r["snippet"]) == (184.29, "USD", "great", "Free Wi-Fi, Bar")


def test_hotels_rejects_past_checkin(fake_http):
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_hotels(make_args(place="X", checkin="2020-01-01", checkout="2020-01-05"))
    assert e.value.kind == "unsupported"


def test_hotels_normalises_compact_dates(fake_http):
    ci = dt.date.today() + dt.timedelta(days=30)
    co = ci + dt.timedelta(days=3)
    fake_http.add("POST", "api.parallel.ai/v1/hotels/search", {"results": [{"name": "H", "url": "https://h.com"}]})
    p_parallel.parallel_hotels(make_args(place="X", checkin=ci.strftime("%Y%m%d"), checkout=co.strftime("%Y%m%d")))
    body = fake_http.calls[0]["body"]
    assert (body["check_in_date"], body["check_out_date"]) == (ci.isoformat(), co.isoformat())


def test_hotels_rejects_bad_hotel_class_and_children_ages(fake_http):
    ci = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    co = (dt.date.today() + dt.timedelta(days=33)).isoformat()
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_hotels(make_args(place="X", checkin=ci, checkout=co, hotel_class="4-5"))
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_hotels(make_args(place="X", checkin=ci, checkout=co, children_ages=["3", "x"]))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


# --- Responses domain filters and search trail (A16) ---------------------------------------------------------


def _answer_reply():
    return {"status": "completed", "output": [
        {"type": "web_search_call", "status": "completed",
         "action": {"type": "search", "query": "nvidia revenue", "queries": ["nvidia revenue", "nvda 10-q"],
                    "sources": None}},
        {"type": "web_search_call", "status": "completed",
         "action": {"type": "open_page", "url": "https://sec.gov/x"}},
        {"type": "message", "content": [{"type": "output_text", "text": "Answer.",
                                         "annotations": [{"type": "url_citation", "url": "https://sec.gov/x",
                                                          "title": "10-Q"}]}]}]}


def test_answer_sends_domain_filters_and_returns_trail(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/responses", _answer_reply())
    res = p_parallel.parallel_answer(make_args(question="nvidia revenue", include=["sec.gov"],
                                               exclude=["sec.gov/archive"]))
    body = fake_http.calls[0]["body"]
    assert body["tools"] == [{"type": "web_search",
                              "filters": {"allowed_domains": ["sec.gov"], "blocked_domains": ["sec.gov/archive"]}}]
    assert res["trail"] == [{"type": "search", "queries": ["nvidia revenue", "nvda 10-q"]},
                            {"type": "open_page", "url": "https://sec.gov/x"}]
    assert res["citations"] == [{"title": "10-Q", "url": "https://sec.gov/x"}]
    assert res["answer"] == "Answer."


def test_answer_without_filters_keeps_old_body(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/responses",
                  {"status": "completed", "output": [{"type": "message", "content": [
                      {"type": "output_text", "text": "Answer."}]}]})
    res = p_parallel.parallel_answer(make_args(question="q"))
    body = fake_http.calls[0]["body"]
    assert "tools" not in body
    assert body == {"model": "parallel", "input": "q", "reasoning": {"effort": "low"}}
    assert "trail" not in res


# --- Interactions (B2) ---------------------------------------------------------------------------------------


def test_research_continue_and_interaction(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/tasks/runs", {"run_id": "run_1", "interaction_id": "int_2"}, once=True)
    fake_http.add("GET", "tasks/runs/run_1", {"status": "completed", "processor": "pro"}, once=True)
    fake_http.add("GET", "tasks/runs/run_1/result", {"output": {"content": "report", "basis": [
        {"field": "key_executives.0", "citations": []}]}}, once=True)
    res = p_parallel.parallel_research(make_args(query="q", effort="auto", max_wait=1, continue_id="int_1"))
    body = fake_http.calls[0]["body"]
    assert body["previous_interaction_id"] == "int_1"
    assert res["interaction"] == "int_2"
    assert res["text"] == "report"
    assert res["grounding"][0]["field"] == "key_executives.0"
    assert core._load_state()["interactions"]["run_1"] == "int_2"


def test_finisher_reads_interaction_from_state(fake_http):
    core._save_state({"interactions": {"run_9": "int_9"}})
    fake_http.add("GET", "tasks/runs/run_9", {"status": "completed", "processor": "base"}, once=True)
    fake_http.add("GET", "tasks/runs/run_9/result", {"output": {"content": "r"}}, once=True)
    res = p_parallel.finish_parallel_research("run_9", 1)
    assert res["interaction"] == "int_9"


# --- EU residency (A12) --------------------------------------------------------------------------------------


def test_eu_search_allows_turbo_fast_and_basic(fake_http, monkeypatch):
    monkeypatch.setenv("WS_EU", "1")
    fake_http.add("POST", "eu.parallel.ai/v1/search", _search_reply())
    res = p_parallel.parallel_search(make_args(query="x", num=3, fast=True))
    call = fake_http.calls[0]
    assert call["url"] == "https://eu.parallel.ai/v1/search"
    assert call["body"]["mode"] == "turbo"
    assert res["mode"] == "turbo"
    assert "basic" not in _notes()
    p_parallel.parallel_search(make_args(query="x", num=3, mode="fast"))
    assert fake_http.calls[-1]["body"]["mode"] == "fast"
    p_parallel.parallel_search(make_args(query="x", num=3, mode="basic"))
    assert fake_http.calls[-1]["body"]["mode"] == "basic"


def test_eu_search_advanced_falls_back_to_basic_with_note_and_cap(fake_http, monkeypatch):
    monkeypatch.setenv("WS_EU", "1")
    fake_http.add("POST", "eu.parallel.ai/v1/search", _search_reply())
    res = p_parallel.parallel_search(make_args(query="x", num=30, deep=True))
    call = fake_http.calls[0]
    assert call["url"] == "https://eu.parallel.ai/v1/search"
    assert call["body"]["mode"] == "basic"
    assert call["body"]["advanced_settings"]["max_results"] == 20
    assert res["mode"] == "basic"
    assert "advanced" in _notes() and "basic" in _notes()


def test_eu_fetch_uses_eu_base(fake_http, monkeypatch):
    monkeypatch.setenv("WS_EU", "1")
    fake_http.add("POST", "eu.parallel.ai/v1/extract", {"results": [{
        "url": "https://a.com", "title": "A", "full_content": "x" * 900}], "errors": []})
    p_parallel.parallel_fetch("https://a.com", make_args(question=None))
    assert fake_http.calls[0]["url"] == "https://eu.parallel.ai/v1/extract"


def test_eu_rejects_responses_and_task(fake_http, monkeypatch):
    monkeypatch.setenv("WS_EU", "1")
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_answer(make_args(question="q"))
    assert e.value.kind == "unsupported"
    with pytest.raises(core.ProviderError) as e:
        p_parallel.parallel_research(make_args(query="q", effort="auto", max_wait=1))
    assert e.value.kind == "unsupported"
    assert fake_http.calls == []


# --- usage (A10, B1) -----------------------------------------------------------------------------------------


def test_usage_without_token_is_empty(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "PARALLEL_ACCESS_TOKEN", "")
    monkeypatch.delenv("PARALLEL_ACCESS_TOKEN", raising=False)
    assert p_parallel.usage() == []
    assert fake_http.calls == []


def test_usage_request_and_credit_line(fake_http, monkeypatch):
    monkeypatch.setitem(core.ENV, "PARALLEL_ACCESS_TOKEN", "oauth-token")
    fake_http.add("GET", "account/service/v1/usage", {"usage": [
        {"start_time": "2026-12-01T00:00:00Z", "end_time": "2026-12-02T00:00:00Z", "line_items": [
            {"product": "Task API v1", "quantity": 1250, "total_cost_cents": 3125},
            {"product": "Search API", "quantity": 10, "total_cost_cents": 100}]}]})
    lines = p_parallel.usage()
    call = fake_http.calls[0]
    assert call["url"] == "https://api.parallel.ai/account/service/v1/usage"
    assert call["headers"]["Authorization"] == "Bearer oauth-token"
    today = core.now_utc().date()
    assert call["params"] == {"start_date": today.replace(day=1).isoformat(),
                              "end_date": (today + dt.timedelta(days=1)).isoformat(), "interval": "monthly"}
    assert any("$32.25" in line for line in lines)
    assert any("$5.00 free credit" in line for line in lines)
    assert any("$27.25" in line for line in lines)


def test_research_auto_uses_cheap_core_and_budget_below_price_is_refused(fake_http):
    fake_http.add("POST", "api.parallel.ai/v1/tasks/runs", {"run_id": "run_9"}, once=True)
    fake_http.add("GET", "tasks/runs/run_9", {"status": "completed"}, once=True)
    fake_http.add("GET", "tasks/runs/run_9/result", {"output": {"content": "r"}}, once=True)
    p_parallel.parallel_research(make_args(query="q", effort="auto", max_wait=1))
    assert fake_http.calls[0]["body"]["processor"] == "core"
    n = len(fake_http.calls)
    with pytest.raises(ProviderError) as e:
        p_parallel.parallel_research(make_args(query="q", effort="high", max_wait=1, budget_usd=0.05))
    assert e.value.kind == "unsupported"
    assert len(fake_http.calls) == n
