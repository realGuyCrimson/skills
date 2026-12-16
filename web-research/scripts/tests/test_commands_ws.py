"""Offline tests for the everyday `ws` command layer (wscore.commands).

Every provider call is served by a canned FakeHTTP reply, so nothing reaches the network.
"""
import json

import pytest

from wscore import commands, core
from wscore.commands import build_parser, main
from wscore.testing import make_args


# --------------------------------------------------------------------------- parser regression

def run(argv):
    """main() as the CLI runs it: fetch and failure paths call sys.exit, so surface the code."""
    try:
        main(argv)
    except SystemExit as e:
        return e.code
    return 0


# Every invocation shown in SKILL.md section 3 (the table's command forms plus the bash examples).
SKILL_EXAMPLES = [
    ["search", "independent benchmarks of vector databases for RAG, 2026", "-n", "6"],
    ["search", "-t", "code", "httpx ReadTimeout raised despite timeout=None"],
    ["search", "-t", "news", "--since", "24h", "EU AI Act enforcement"],
    ["fetch", "https://example.com/report.pdf", "-q", "What was Q3 revenue?"],
    ["crawl", "https://docs.example.com/guide", "--limit", "40", "--save", "C:/tmp/ws-crawl"],
    ["agent", "https://example-shop.com", "filter to 4+ stars, return the first 5 names and prices"],
    ["search", "q", "-t", "web", "-n", "8", "--include", "a.com,b.org", "--exclude", "c.com",
     "--since", "7d", "--until", "24h", "--country", "US", "--content", "text", "--fast", "--deep",
     "--objective", "o", "--alt-query", "x", "--multi", "--as-of", "2026-03-01"],
    ["fetch", "https://a.com", "-q", "q", "--fresh", "--full-page", "--wait", "3000", "--stealth",
     "--max-chars", "30000", "--save", "DIR"],
    ["similar", "https://a.com", "-n", "5", "--include", "a.com", "--exclude", "b.com", "--since", "7d"],
    ["answer", "q", "--deep", "--schema", "@schema.json"],
    ["map", "https://a.com", "--search", "topic", "--limit", "200", "--subdomains"],
    ["crawl", "https://a.com", "--limit", "25", "--include-paths", "docs/.*", "--exclude-paths", "x/.*",
     "--depth", "2", "--save", "DIR", "--max-chars", "4000", "--max-wait", "300"],
    ["agent", "https://a.com", "goal", "--schema", "@s.json", "--stealth", "--proxy", "US", "--max-wait", "480"],
    ["research", "q", "--effort", "auto", "--schema", "@s.json", "--max-wait", "480"],
    ["research", "q", "--effort", "low"],
    ["research", "q", "--effort", "medium"],
    ["research", "q", "--effort", "high"],
    ["research", "q", "--effort", "xhigh"],
    ["job", "exa-research:abc"],
    ["status"],
    ["test"],
    ["test", "exa", "brave"],
    ["reset"],
    ["reset", "exa"],
    ["search", "q", "-p", "exa,brave", "--only", "--json", "--timeout", "30"],
]


@pytest.mark.parametrize("argv", SKILL_EXAMPLES)
def test_skill_section_3_examples_still_parse(argv):
    a = build_parser().parse_args(argv)
    assert a.cmd == argv[0]
    assert callable(a.fn)


def test_research_effort_help_states_auto_semantics(capsys):
    with pytest.raises(SystemExit) as e:
        build_parser().parse_args(["research", "-h"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "exa auto is metered only with" in out
    assert "tinyfish research needs" in out
    assert "an explicit --effort high|max or --budget" in out
    assert "run real-money jobs and need --yes" in out


def test_research_yes_flag_parses():
    assert build_parser().parse_args(["research", "q", "--yes"]).yes is True
    assert build_parser().parse_args(["research", "q"]).yes is False


def test_new_search_and_find_forms_parse():
    a = build_parser().parse_args(["search", "-t", "images", "cat", "--goggle", "g1", "--goggle", "g2",
                                   "--safesearch", "strict", "--lat", "1.5", "--lon", "2.5", "--city", "Paris",
                                   "--repo", "a/b", "--code-lang", "py", "--min-stars", "10",
                                   "--jurisdiction", "us-ca", "--court", "9th", "--papers-index",
                                   "--author", "A", "--category", "cs", "--schema", "@s.json"])
    assert a.type == "images"
    assert a.goggles == ["g1", "g2"]
    assert a.lang_filter == "py" and a.min_stars == 10
    assert a.jurisdiction == "us-ca" and a.papers_index and a.authors == ["A"]
    b = build_parser().parse_args(["find", "flights", "Tokyo", "--from", "SFO", "--to", "NRT",
                                   "--depart", "2026-06-01", "--return", "2026-06-09", "--passengers", "2",
                                   "--cabin", "business", "--max-stops", "1"])
    assert b.kind == "flights" and b.origin == ["SFO"] and b.return_date == "2026-06-09"


# --------------------------------------------------------------------------- search routing

def test_search_images_uses_the_images_op(fake_http, capsys):
    fake_http.add("GET", "images/search", {"results": [
        {"title": "A cat", "url": "https://example.com/cat",
         "properties": {"width": 640, "height": 480, "url": "https://img.example/cat.jpg"}}]})
    main(["search", "-t", "images", "-p", "brave", "--only", "cat pictures"])
    out = capsys.readouterr().out
    assert out.startswith("# search_images ") and "via brave" in out
    assert "[1] A cat" in out
    assert fake_http.calls[0]["url"].endswith("/images/search")


def test_search_as_of_routes_exa_with_snapshot(fake_http):
    fake_http.add("POST", "api.exa.ai/search", {"results": [
        {"url": "https://a.com/x", "title": "A", "highlights": ["hi"]}]})
    main(["search", "--as-of", "2026-03-01", "-p", "exa", "--only", "x"])
    body = fake_http.calls[0]["body"]
    assert body["contents"]["snapshotAsOf"] == "2026-03-01T00:00:00.000Z"


def test_search_json_output(fake_http, capsys):
    fake_http.add("POST", "api.exa.ai/search", {"results": [
        {"url": "https://a.com/x", "title": "A", "highlights": ["hi"]}]})
    main(["search", "-p", "exa", "--only", "--json", "x"])
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True and data["provider"] == "exa"
    assert data["data"]["results"][0]["url"] == "https://a.com/x"


def test_search_all_failed_exits_2(fake_http, capsys):
    fake_http.add("POST", "api.exa.ai/search", core.ProviderError("exhausted", "no credits"))
    with pytest.raises(SystemExit) as e:
        main(["search", "-p", "exa", "--only", "x"])
    assert e.value.code == 2
    assert "# ALL PROVIDERS FAILED for search" in capsys.readouterr().out


# --------------------------------------------------------------------------- fetch

def test_fetch_passes_max_age_hours_and_selectors(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [
        {"url": "https://example.com", "title": "T", "content": "x" * 1000}]})
    assert run(["fetch", "https://example.com", "-p", "keenable", "--only",
                "--max-age-hours", "24", "--select", "main", "--drop", "nav"]) == 0
    body = fake_http.calls[0]["body"]
    assert body["retrieval"] == {"max_age_hours": 24}
    assert body["urls"] == ["https://example.com"]


def test_fetch_stored_only_maps_to_offline(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [
        {"url": "https://example.com", "title": "T", "content": "x" * 1000}]})
    assert run(["fetch", "https://example.com", "-p", "keenable", "--only", "--stored-only"]) == 0
    assert fake_http.calls[0]["body"]["retrieval"] == {"max_age_hours": -1}


def test_fetch_many_urls_batches_for_one_provider(fake_http, capsys):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [
        {"url": "https://a.com", "title": "A", "content": "a" * 1000},
        {"url": "https://b.com", "title": "B", "content": "b" * 1000}]})
    assert run(["fetch", "https://a.com", "https://b.com", "-p", "keenable", "--only"]) == 0
    assert len(fake_http.calls) == 1
    assert fake_http.calls[0]["body"]["urls"] == ["https://a.com", "https://b.com"]
    out = capsys.readouterr().out
    assert "fetch https://a.com" in out and "fetch https://b.com" in out


def test_fetch_formats_json_and_exit_code(fake_http, capsys):
    fake_http.add("POST", "api.keenable.ai/v1/fetch", {"results": [
        {"url": "https://example.com", "title": "T", "content": "x" * 1000}]})
    assert run(["fetch", "https://example.com", "-p", "keenable", "--only", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["ok"] is True and data[0]["data"]["content"]


def test_fetch_proxy_help_is_truthful_per_provider(capsys):
    with pytest.raises(SystemExit) as e:
        build_parser().parse_args(["fetch", "-h"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "basic|enhanced|auto" in out
    assert "2-letter country code" in out
    assert "HOST:PORT" in out


# ------------------------------------------------------------------------- until raw

def _keenable_search_reply():
    return {"mode": "pro", "results": [{"title": "A", "url": "https://a.com/1", "snippet": "s"}]}


def test_search_bare_until_keeps_the_whole_day(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", _keenable_search_reply())
    assert run(["search", "-p", "keenable", "--only", "--until", "2026-12-12", "q"]) == 0
    assert fake_http.calls[0]["body"]["published_before"] == "2026-12-12"


def test_search_explicit_midnight_until_is_not_widened(fake_http):
    fake_http.add("POST", "api.keenable.ai/v1/search", _keenable_search_reply())
    assert run(["search", "-p", "keenable", "--only", "--until", "2026-12-12T00:00:00Z", "q"]) == 0
    assert fake_http.calls[0]["body"]["published_before"] == "2026-12-12T00:00:00Z"


# --------------------------------------------------------------------------- find

def test_find_places_prints_numbered_list(fake_http, capsys):
    fake_http.add("GET", "local/place_search", {"results": [
        {"title": "Blue Bottle", "postal_address": {"displayAddress": "1 Main St"},
         "rating": {"ratingValue": 4.5, "reviewCount": 120}, "url": "https://cafe.example",
         "coordinates": [37.7, -122.4], "description": "coffee"}]})
    main(["find", "places", "-p", "brave", "--only", "--near", "San Francisco", "coffee"])
    out = capsys.readouterr().out
    assert "[1] Blue Bottle" in out
    assert "rating 4.5" in out
    assert "1 Main St" in out
    assert "https://cafe.example" in out


def test_find_json_output(fake_http, capsys):
    fake_http.add("GET", "local/place_search", {"results": [
        {"title": "Blue Bottle", "postal_address": {"displayAddress": "1 Main St"}, "url": "https://cafe.example"}]})
    main(["find", "places", "-p", "brave", "--only", "--json", "--near", "SF", "coffee"])
    data = json.loads(capsys.readouterr().out)
    assert data["op"] == "places" and data["data"]["results"][0]["name"] == "Blue Bottle"


def test_find_shopping_passes_price_filters(fake_http, capsys):
    fake_http.add("POST", "shopping/search", {"results": [
        {"title": "USB-C Hub", "price": 19.99, "currency": "USD", "merchant": "Shop", "url": "https://shop.example/hub"}]})
    main(["find", "shopping", "usb c hub", "-p", "parallel", "--only",
          "--min-price", "10", "--max-price", "50", "--condition", "new"])
    body = fake_http.calls[0]["body"]
    assert body["min_price"] == 10.0 and body["max_price"] == 50.0 and body["condition"] == "new"
    out = capsys.readouterr().out
    assert "[1] USB-C Hub" in out and "USD 19.99" in out


def test_find_rich_prints_text(fake_http, capsys):
    fake_http.add("GET", "web/search", {"rich": {"hint": {"callback_key": "k1", "vertical": "weather"}}})
    fake_http.add("GET", "web/rich", {"results": [
        {"subtype": "weather", "weather": {"current_weather": {"description": "sunny", "temperature": 21}}}]})
    main(["find", "rich", "-p", "brave", "--only", "weather in Paris"])
    out = capsys.readouterr().out
    assert "# rich" in out and "sunny" in out


# --------------------------------------------------------------------------- interact

def test_interact_runs_prompt_and_stops_session(fake_http, capsys):
    fake_http.add("POST", "/scrape/abc/interact", {"output": "clicked the button"})
    fake_http.add("POST", "v2/scrape", {"data": {"metadata": {"scrapeId": "abc"}}})
    fake_http.add("DELETE", "/scrape/abc/interact", {})
    main(["interact", "https://example.com", "-p", "firecrawl", "--only", "click the button"])
    out = capsys.readouterr().out
    assert "clicked the button" in out
    assert [c["method"] for c in fake_http.calls] == ["POST", "POST", "DELETE"]


# --------------------------------------------------------------------------- research and jobs

def test_research_passes_budget_continue_and_domains(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {"id": "run1", "status": "completed"})
    fake_http.add("GET", "api.exa.ai/agent/runs/run1", {"id": "run1", "status": "completed"})
    main(["research", "-p", "exa", "--only", "--effort", "ultra", "--budget", "2", "--yes",
          "--continue", "prev", "--include", "a.com,b.org", "q"])
    body = fake_http.calls[0]["body"]
    assert body["effort"] == "ultra"
    assert body["budget"]["maxCostDollars"] == 2.0
    assert body["previousRunId"] == "prev"


def test_research_ultra_without_yes_refuses_and_names_cost(fake_http, capsys):
    with pytest.raises(SystemExit) as e:
        main(["research", "-p", "exa", "--only", "--effort", "ultra", "q"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "real-money job" in err and "no provider was called" in err
    assert "exa: ultra needs --budget" in err
    assert "pass --yes" in err
    assert fake_http.calls == []


def test_research_max_without_yes_names_the_tinyfish_price(fake_http, capsys):
    with pytest.raises(SystemExit) as e:
        main(["research", "-p", "tinyfish", "--only", "--effort", "max", "q"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "tinyfish: max run about $3" in err
    assert fake_http.calls == []


def test_research_default_auto_does_not_need_yes(fake_http):
    fake_http.add("POST", "api.exa.ai/agent/runs", {"id": "run1", "status": "completed"})
    fake_http.add("GET", "api.exa.ai/agent/runs/run1", {"id": "run1", "status": "completed",
                                                        "output": {"text": "report"}})
    assert run(["research", "-p", "exa", "--only", "q"]) == 0
    assert fake_http.calls[0]["body"]["effort"] == "low"  # auto is not metered without --budget


def test_research_ultra_dry_run_needs_no_yes(capsys, monkeypatch):
    monkeypatch.setitem(core.ENV, "WS_DRY_RUN", "1")
    assert run(["research", "-p", "exa", "--only", "--effort", "ultra", "--budget", "2", "q"]) == 0
    captured = capsys.readouterr()
    assert "# DRY-RUN POST" in captured.out and '"effort": "ultra"' in captured.out
    assert "real-money job" not in captured.err


def test_job_cancel_calls_the_cancel_route(fake_http, capsys):
    fake_http.add("POST", "agent/runs/run1/stop", {"status": "stopped"})
    main(["job", "exa-research:run1", "--cancel"])
    assert capsys.readouterr().out.strip() == "stopped"


# --------------------------------------------------------------------------- status / test / stubs

def test_status_shows_keyless_mode_and_ws_eu(fake_http, capsys, monkeypatch):
    monkeypatch.setitem(core.ENV, "TAVILY_API_KEY", "")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("WS_EU", "1")
    main(["status"])
    out = capsys.readouterr().out
    assert "keyless mode (fetch, search only)" in out
    assert "WS_EU" in out


def test_status_usage_prints_every_registry_entry(fake_http, capsys, monkeypatch):
    monkeypatch.setattr(commands, "USAGE", {"tavily": lambda: ["tavily plan: test", "tavily key: 1 / 10"]})
    main(["status", "--usage"])
    out = capsys.readouterr().out
    assert "tavily plan: test" in out and "tavily key: 1 / 10" in out


def test_status_usage_prefixes_unlabelled_lines_without_doubling(fake_http, capsys, monkeypatch):
    monkeypatch.setattr(commands, "USAGE", {
        "context": lambda: ["plan: Free", "credits: 10 remaining"],
        "tinyfish": lambda: ["wallet balance: 7.50 USD", "rates: agent 0.016/step"],
        "firecrawl": lambda: ["firecrawl: 5 credits left"],
        "tavily": lambda: ["tavily plan: test"],
        "keenable": lambda: ["keenable balance: $1"],
    })
    main(["status", "--usage"])
    out = capsys.readouterr().out
    assert "  context: plan: Free" in out
    assert "  context: credits: 10 remaining" in out
    assert "  tinyfish: wallet balance: 7.50 USD" in out
    assert "  tinyfish: rates: agent 0.016/step" in out
    assert "  firecrawl: 5 credits left" in out
    assert "firecrawl: firecrawl:" not in out
    assert "  tavily plan: test" in out and "tavily: tavily" not in out
    assert "  keenable balance: $1" in out and "keenable: keenable" not in out


def test_test_probes_keyless_search(fake_http, capsys, monkeypatch):
    monkeypatch.setitem(core.ENV, "TAVILY_API_KEY", "")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    fake_http.add("POST", "api.tavily.com/search", {"results": [{"url": "https://a.com", "title": "A"}]})
    main(["test", "tavily"])
    out = capsys.readouterr().out
    assert "(keyless)" in out and "https://a.com" in out


def test_typed_searches_use_their_own_chain_order(fake_http, monkeypatch, capsys):
    from wscore import commands as cm
    assert cm.search_op("web") == "search"
    for t in ("news", "code", "papers", "people", "company", "images"):
        assert cm.search_op(t) == f"search_{t}"
    seen = []

    def fake_chain(op, order, adapters, call):
        seen.append((op, list(order)))
        raise SystemExit(0)
    monkeypatch.setattr(cm, "run_chain", fake_chain)
    with pytest.raises(SystemExit):
        main(["search", "-t", "papers", "q"])
    assert seen[0][0] == "search_papers"
    assert seen[0][1][:3] == ["exa", "context", "tinyfish"]  # the search_papers chain, not the web chain


def test_as_of_refused_for_non_text_types(capsys):
    with pytest.raises(SystemExit) as e:
        main(["search", "-t", "images", "--as-of", "2026-03-01", "cats"])
    assert e.value.code != 0
    assert "--as-of" in capsys.readouterr().err


def test_job_handle_with_path_characters_is_refused(capsys):
    with pytest.raises(SystemExit):
        main(["job", "exa-research:../search", "--cancel"])
    assert "id may only contain" in capsys.readouterr().err


def test_print_results_tolerates_numeric_extra(capsys):
    core.print_results([{"title": "T", "url": "https://a.com", "extra": 0.93, "snippet": "s"}], make_args(content="highlights", snippet_chars=600))
    assert "0.93" in capsys.readouterr().out
