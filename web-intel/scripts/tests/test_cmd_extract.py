"""Offline tests for wintel.cmd_extract: `wi extract`, `wi parse`, `wi brand` (command layer, canned replies)."""
from __future__ import annotations

import json

import pytest

from wintel import cmd_extract as cmd
from wintel import i_firecrawl as fc
from wintel.registry import OPS
from wscore.core import NOTES, ProviderError
from wscore.testing import make_args
from wintel.commands import main


def _run(argv):
    with pytest.raises(SystemExit) as e:
        main(argv)
    return e.value.code


def test_extract_single_url(fake_http, capsys):
    fake_http.add("POST", "v2/scrape", {"success": True, "data": {"json": {"price": 3}}})
    code = _run(["extract", "https://shop.test/x", "--prompt", "the price", "-p", "firecrawl", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    records = json.loads(out)
    assert records == [{"url": "https://shop.test/x", "ok": True, "provider": "firecrawl", "data": {"price": 3}}]
    assert "# [1/1] https://shop.test/x -> firecrawl" in err
    assert "estimated cost" not in err  # one URL never prompts
    assert fake_http.calls[0]["body"]["formats"] == [{"type": "json", "prompt": "the price"}]


def test_extract_urls_file_to_csv(fake_http, capsys, tmp_path):
    fake_http.add("POST", "v2/scrape", {"success": True, "data": {"json": {"a": 1, "b": {"c": 2}}}})
    urls = tmp_path / "urls.csv"
    urls.write_text("url\nhttps://a.test/1\nhttps://a.test/2\n", encoding="utf-8")
    out = tmp_path / "records.csv"
    code = _run(["extract", "--urls-file", str(urls), "--prompt", "rows", "-p", "firecrawl", "--only",
                 "--concurrency", "2", "--out", str(out)])
    stdout, err = capsys.readouterr()
    assert code == 0 and stdout == ""
    text = out.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == "url,ok,provider,a,b"
    assert lines[1].startswith('https://a.test/1,True,firecrawl,1,"{""c"": 2}"')
    assert len(lines) == 3 and "# [2/2]" in err


def test_extract_all_failed_exits_2(fake_http, capsys):
    fake_http.add("POST", "v2/scrape", ProviderError("empty", "nothing extracted"))
    code = _run(["extract", "https://x.test", "--prompt", "y", "-p", "firecrawl", "--only"])
    out, err = capsys.readouterr()
    assert code == 2
    rec = json.loads(out)[0]
    assert rec["ok"] is False and "empty" in rec["error"]
    assert "FAILED" in err and "firecrawl (empty: nothing extracted)" in err


def test_extract_pending_exits_3(monkeypatch, capsys):
    def pending(url, a):
        raise cmd.JobPending("tinyfish-agent:r1", "running")

    monkeypatch.setitem(OPS["extract"], "firecrawl", pending)
    code = _run(["extract", "https://x.test", "--prompt", "y", "-p", "firecrawl", "--only"])
    out, err = capsys.readouterr()
    assert code == 3
    assert json.loads(out)[0]["pending"] == "tinyfish-agent:r1"
    assert "pending job tinyfish-agent:r1" in err


def test_extract_json_envelope(fake_http, capsys):
    fake_http.add("POST", "v2/scrape", {"success": True, "data": {"json": {"t": "x"}}})
    code = _run(["extract", "https://x.test", "--prompt", "y", "--json", "-p", "firecrawl", "--only"])
    out, _ = capsys.readouterr()
    env = json.loads(out)
    assert code == 0 and env["op"] == "extract" and env["ok"] is True
    assert env["data"][0]["data"] == {"t": "x"}


def test_extract_large_batch_needs_yes(fake_http, capsys, tmp_path):
    urls = tmp_path / "batch.txt"
    urls.write_text("\n".join(f"https://x.test/{i}" for i in range(60)), encoding="utf-8")
    code = _run(["extract", "--urls-file", str(urls), "--prompt", "y", "-p", "context", "--only"])
    _, err = capsys.readouterr()
    assert code == 2 and "Re-run with --yes" in err
    assert fake_http.calls == []


def test_extract_needs_schema_or_prompt(fake_http, capsys):
    code = _run(["extract", "https://x.test", "-p", "firecrawl", "--only"])
    _, err = capsys.readouterr()
    assert code == 1 and "needs --schema and/or --prompt" in err
    assert fake_http.calls == []


def test_per_url_usd_counts_firecrawl_extras():
    base = cmd._per_url_usd("firecrawl", make_args())
    flags = cmd._per_url_usd("firecrawl", make_args(zdr=True, redact_pii=True))
    assert base == pytest.approx(5 * 0.005)
    assert flags == pytest.approx(10 * 0.005)


def test_per_url_usd_firecrawl_provider_routed():
    # docs.firecrawl.dev/billing#provider-routed-urls upper bounds + 4 for the json format
    assert cmd._per_url_usd("firecrawl", make_args(), "https://www.linkedin.com/in/alice") == pytest.approx(44 * 0.005)
    assert cmd._per_url_usd("firecrawl", make_args(), "https://linkedin.com/company/acme") == pytest.approx(44 * 0.005)
    assert cmd._per_url_usd("firecrawl", make_args(), "https://www.linkedin.com/posts/abc") == pytest.approx(6 * 0.005)
    assert cmd._per_url_usd("firecrawl", make_args(), "https://www.linkedin.com/pulse/some-title") == pytest.approx(6 * 0.005)
    assert cmd._per_url_usd("firecrawl", make_args(), "https://www.linkedin.com/feed/update/urn:li:activity:1") == pytest.approx(6 * 0.005)
    assert cmd._per_url_usd("firecrawl", make_args(), "https://www.instagram.com/alice") == pytest.approx(25 * 0.005)
    assert cmd._per_url_usd("firecrawl", make_args(), "https://www.tiktok.com/@a/video/1") == pytest.approx(34 * 0.005)
    assert cmd._per_url_usd("firecrawl", make_args(), "https://x.com/a/status/1") == pytest.approx(9 * 0.005)
    assert cmd._per_url_usd("firecrawl", make_args(), "https://mobile.twitter.com/a") == pytest.approx(9 * 0.005)
    # ZDR/redactPII cannot be used on routed URLs, so their surcharges never apply
    flagged = make_args(zdr=True, redact_pii=True)
    assert cmd._per_url_usd("firecrawl", flagged, "https://www.linkedin.com/in/alice") == pytest.approx(44 * 0.005)


def test_estimate_extract_routed_lookalike_hosts_not_priced(fake_http):
    NOTES.clear()
    urls = ["https://notlinkedin.com/in/alice", "https://linkedin.com.evil.test/in/alice",
            "https://instagram.com.evil.test/alice", "https://notx.com/a",
            "https://evil.test/?u=https://www.tiktok.com/@a/video/1", "https://linkedin.com/jobs/view/abc"]
    est = cmd._estimate_extract(["firecrawl"], urls, make_args())
    assert est == pytest.approx(len(urls) * 5 * 0.005)
    assert not NOTES
    NOTES.clear()


def test_estimate_extract_mixed_list_prices_routed_urls(fake_http):
    NOTES.clear()
    urls = ["https://shop.test/x", "https://www.linkedin.com/in/alice",
            "https://www.tiktok.com/@a/video/1", "https://notlinkedin.com/in/bob"]
    est = cmd._estimate_extract(["firecrawl"], urls, make_args())
    assert est == pytest.approx((5 + 44 + 34 + 5) * 0.005)
    routed_notes = [n for n in NOTES if "provider-routed URL" in n]
    assert len(routed_notes) == 2
    assert any("linkedin.com/in/alice" in n and "44 credits" in n for n in routed_notes)
    assert any("tiktok.com/@a/video/1" in n and "34 credits" in n for n in routed_notes)
    NOTES.clear()


def test_extract_routed_url_refused_above_max_cost(fake_http, capsys):
    code = _run(["extract", "https://www.linkedin.com/in/alice", "--prompt", "y", "-p", "firecrawl",
                 "--only", "--max-cost", "0.10"])
    _, err = capsys.readouterr()
    assert code == 2 and "estimated $0.22" in err and "above --max-cost" in err
    assert fake_http.calls == []


def test_extract_mixed_list_notes_routed_url(fake_http, capsys):
    NOTES.clear()
    fake_http.add("POST", "v2/scrape", {"success": True, "data": {"json": {"x": 1}}})
    code = _run(["extract", "https://shop.test/x", "https://www.linkedin.com/in/alice", "--prompt", "y",
                 "-p", "firecrawl", "--only", "--concurrency", "1"])
    out, err = capsys.readouterr()
    assert code == 0 and len(json.loads(out)) == 2 and len(fake_http.calls) == 2
    assert "provider-routed URL https://www.linkedin.com/in/alice" in err
    assert "44 credits" in err


@pytest.mark.parametrize("flag", ["--zdr", "--redact-pii"])
def test_extract_routed_url_with_privacy_flag_refused_before_request(fake_http, capsys, flag):
    code = _run(["extract", "https://shop.test/x", "https://www.linkedin.com/in/alice", "--prompt", "y",
                 "-p", "firecrawl", "--only", flag])
    _, err = capsys.readouterr()
    assert code == 1
    assert "https://www.linkedin.com/in/alice" in err
    assert flag in err
    assert fake_http.calls == []


def test_extract_privacy_flag_without_firecrawl_dies_before_request(fake_http, capsys):
    code = _run(["extract", "https://www.linkedin.com/in/alice", "--prompt", "y",
                 "-p", "context", "--only", "--zdr", "--redact-pii"])
    _, err = capsys.readouterr()
    assert code == 1
    assert "--zdr" in err and "--redact-pii" in err and "Firecrawl" in err
    assert fake_http.calls == []


def test_extract_routed_url_privacy_flag_refuses_before_any_provider(fake_http, capsys):
    code = _run(["extract", "https://www.linkedin.com/in/alice", "--prompt", "y",
                 "-p", "context", "--zdr", "--concurrency", "1"])
    _, err = capsys.readouterr()
    assert code == 1
    assert "provider-routed" in err and "--zdr" in err
    assert "https://www.linkedin.com/in/alice" in err
    assert fake_http.calls == []


def test_extract_privacy_flag_ignores_other_providers_in_order(fake_http, capsys):
    fake_http.add("POST", "v2/scrape", {"success": True, "data": {"json": {"x": 1}}})
    code = _run(["extract", "https://shop.test/x", "--prompt", "y", "-p", "context", "--zdr"])
    out, err = capsys.readouterr()
    assert code == 0
    assert json.loads(out)[0]["provider"] == "firecrawl"
    assert len(fake_http.calls) == 1 and "v2/scrape" in fake_http.calls[0]["url"]
    assert fake_http.calls[0]["body"]["zeroDataRetention"] is True


def test_extract_privacy_flag_refuses_unavailable_firecrawl(fake_http, capsys, monkeypatch):
    import wscore.core as core
    monkeypatch.setitem(core.ENV, "FIRECRAWL_API_KEY", "")
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    code = _run(["extract", "https://shop.test/x", "--prompt", "y", "-p", "firecrawl,context", "--zdr"])
    _, err = capsys.readouterr()
    assert code == 1 and "unavailable" in err and "--zdr" in err
    assert fake_http.calls == []


def test_extract_cost_allowance_drops_dearer_fallback(fake_http, capsys, tmp_path):
    urls = tmp_path / "urls.txt"
    urls.write_text("\n".join(f"https://www.linkedin.com/in/p{i}" for i in range(20)), encoding="utf-8")
    fake_http.add("POST", "web/scrape", ProviderError("empty", "nothing extracted"))
    code = _run(["extract", "--urls-file", str(urls), "--prompt", "y", "-p", "context,firecrawl",
                 "--only", "--max-cost", "0.25", "--concurrency", "1"])
    out, err = capsys.readouterr()
    assert code == 2
    assert "firecrawl dropped" in err and "0.25" in err
    assert len(fake_http.calls) == 20
    assert all("web/scrape" in c["url"] for c in fake_http.calls)


def test_extract_default_confirmation_gate_drops_dear_fallback(fake_http, capsys):
    fake_http.add("POST", "v2/scrape", ProviderError("empty", "nothing extracted"))
    code = _run(["extract", "https://x.test", "--prompt", "y", "-p", "firecrawl,tinyfish", "--only"])
    out, err = capsys.readouterr()
    assert code == 2
    assert "tinyfish dropped" in err
    assert len(fake_http.calls) == 1 and "v2/scrape" in fake_http.calls[0]["url"]


def test_extract_cost_allowance_keeps_dear_fallback_with_yes(fake_http):
    urls = ["https://x.test"]
    assert cmd._extract_order_within_allowance(["firecrawl", "tinyfish"], urls, make_args()) == ["firecrawl"]
    assert cmd._extract_order_within_allowance(
        ["firecrawl", "tinyfish"], urls, make_args(yes=True)) == ["firecrawl", "tinyfish"]


@pytest.mark.parametrize("value", ["0", "-1", "nan", "not-a-number"])
def test_firecrawl_credit_rate_bad_env_falls_back_to_default(fake_http, monkeypatch, value):
    import wscore.core as core
    monkeypatch.setitem(core.ENV, "WS_FIRECRAWL_USD_PER_CREDIT", value)
    assert cmd._fc_rate() == pytest.approx(0.005)
    assert fc._credit_rate() == pytest.approx(0.005)


def test_extract_redact_pii_optional_value_keeps_url(fake_http, capsys):
    fake_http.add("POST", "v2/scrape", {"success": True, "data": {"json": {"x": 1}}})
    code = _run(["extract", "--redact-pii", "https://shop.test/x", "--prompt", "y",
                 "-p", "firecrawl", "--only"])
    out, _ = capsys.readouterr()
    assert code == 0
    assert json.loads(out)[0]["url"] == "https://shop.test/x"
    body = fake_http.calls[0]["body"]
    assert body["url"] == "https://shop.test/x" and body["redactPII"] is True


def test_extract_dry_run_prints_notes(capsys, monkeypatch, tmp_path):
    import wscore.core as core
    NOTES.clear()
    monkeypatch.setitem(core.ENV, "FIRECRAWL_API_KEY", "test-key")
    monkeypatch.setattr(core, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setenv("WS_DRY_RUN", "1")
    code = _run(["extract", "https://www.linkedin.com/in/alice", "--prompt", "y",
                 "-p", "firecrawl", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    assert "# DRY-RUN" in out
    assert "provider-routed URL https://www.linkedin.com/in/alice" in err


def test_parse_privacy_flag_dies_before_non_firecrawl_provider(fake_http, monkeypatch, tmp_path, capsys):
    calls = []

    def other_parse(path, a):
        calls.append(path)
        return {"content": "leak", "title": ""}

    monkeypatch.setitem(OPS["parse"], "context", other_parse)
    doc = tmp_path / "x.txt"
    doc.write_text("hello", encoding="utf-8")
    code = _run(["parse", str(doc), "-p", "context", "--only", "--redact-pii"])
    _, err = capsys.readouterr()
    assert code == 1 and "Firecrawl" in err and "--redact-pii" in err
    assert calls == []


def test_parse_privacy_flag_restricts_order_to_firecrawl(fake_http, monkeypatch, tmp_path, capsys):
    calls = []

    def other_parse(path, a):
        calls.append(path)
        return {"content": "leak", "title": ""}

    monkeypatch.setitem(OPS["parse"], "context", other_parse)
    monkeypatch.setattr(fc, "_send_multipart", lambda *a, **k: {
        "success": True, "data": {"markdown": "body", "metadata": {}}})
    doc = tmp_path / "x.txt"
    doc.write_text("hello", encoding="utf-8")
    code = _run(["parse", str(doc), "-p", "context,firecrawl", "--redact-pii"])
    out, _ = capsys.readouterr()
    assert code == 0 and out.strip() == "body"
    assert calls == []


def test_per_url_usd_tinyfish_and_exa_prices():
    assert cmd._per_url_usd("tinyfish", make_args()) == pytest.approx(150 * 0.016)
    assert cmd._per_url_usd("tinyfish", make_args(max_steps=10)) == pytest.approx(10 * 0.016)
    assert cmd._per_url_usd("tinyfish", make_args(max_cost=0.05)) == pytest.approx(3 * 0.016)
    assert cmd._per_url_usd("exa", make_args()) == pytest.approx(0.001)


def test_tinyfish_extract_confirms_without_yes(fake_http, capsys):
    code = _run(["extract", "https://x.test", "--prompt", "y", "-p", "tinyfish", "--only"])
    _, err = capsys.readouterr()
    assert code == 2 and "Re-run with --yes" in err
    assert fake_http.calls == []


def test_tinyfish_extract_refuses_above_max_cost(fake_http, capsys):
    code = _run(["extract", "https://x.test", "--prompt", "y", "-p", "tinyfish", "--only", "--max-cost", "0.01"])
    _, err = capsys.readouterr()
    assert code == 2 and "above --max-cost" in err
    assert fake_http.calls == []


def test_parse_prints_and_clips(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(fc, "_send_multipart", lambda *a, **k: {
        "success": True, "data": {"markdown": "hello world", "metadata": {"title": "T"}}})
    doc = tmp_path / "report.pdf"
    doc.write_bytes(b"%PDF-1.4 x")
    code = _run(["parse", str(doc), "--max-chars", "5", "-p", "firecrawl", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    assert out.startswith("hello\n\n[... truncated: 6 more chars")
    assert "# parse report.pdf via firecrawl" in err


def test_parse_save_writes_markdown(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(fc, "_send_multipart", lambda *a, **k: {
        "success": True, "data": {"markdown": "# Body", "metadata": {"title": "Doc"}}})
    doc = tmp_path / "report.docx"
    doc.write_bytes(b"PK\x03\x04 x")
    target = tmp_path / "out"
    code = _run(["parse", str(doc), "--save", str(target), "-p", "firecrawl", "--only"])
    out, err = capsys.readouterr()
    assert code == 0 and out == ""
    assert (target / "report.md").read_text(encoding="utf-8") == "# Body"
    assert "# saved" in err and "6 chars" in err


def test_parse_surfaces_adapter_error(monkeypatch, tmp_path, capsys):
    def too_big(path, a):
        raise ProviderError("unsupported", f"Firecrawl /parse accepts at most 50 MB per request ({path} is larger)")

    monkeypatch.setitem(OPS["parse"], "firecrawl", too_big)
    doc = tmp_path / "big.pdf"
    doc.write_bytes(b"%PDF")
    code = _run(["parse", str(doc), "-p", "firecrawl", "--only"])
    _, err = capsys.readouterr()
    assert code == 2 and "at most 50 MB" in err


def test_parse_glob(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(fc, "_send_multipart", lambda *a, **k: {
        "success": True, "data": {"markdown": "x", "metadata": {}}})
    for name in ("a.html", "b.html"):
        (tmp_path / name).write_text("<p>x</p>", encoding="utf-8")
    code = _run(["parse", str(tmp_path / "*.html"), "-p", "firecrawl", "--only"])
    out, err = capsys.readouterr()
    assert code == 0 and out.count("\nx") == 1
    assert "# parse: 2/2 files ok" in err


def test_brand_domain(fake_http, capsys):
    fake_http.add("POST", "brand/retrieve", {"brand": {"domain": "acme.test", "colors": [{"hex": "#000"}]}})
    code = _run(["brand", "acme.test", "-p", "context", "--only"])
    out, _ = capsys.readouterr()
    rec = json.loads(out)[0]
    assert code == 0 and rec["input"] == "acme.test" and rec["data"]["domain"] == "acme.test"
    body = fake_http.calls[0]["body"]
    assert body["type"] == "by_domain" and body["domain"] == "acme.test"


def test_brand_by_name(fake_http, capsys):
    fake_http.add("POST", "brand/retrieve", {"brand": {"name": "Acme"}})
    code = _run(["brand", "Acme", "--by", "name", "-p", "context", "--only"])
    out, _ = capsys.readouterr()
    assert code == 0 and json.loads(out)[0]["ok"] is True
    assert fake_http.calls[0]["body"]["type"] == "by_name"


def test_parse_json_envelope(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(fc, "_send_multipart", lambda *a, **k: {
        "success": True, "data": {"markdown": "body", "metadata": {"title": "T"}}})
    doc = tmp_path / "x.md"
    doc.write_text("# hi", encoding="utf-8")
    code = _run(["parse", str(doc), "--json", "--max-chars", "0", "-p", "firecrawl", "--only"])
    out, _ = capsys.readouterr()
    env = json.loads(out)
    assert code == 0 and env["op"] == "parse" and env["data"][0]["content"] == "body"


def _parse_options_from(calls):
    body = calls[-1]["body"]
    raw = body.split(b'name="options"\r\n\r\n', 1)[1].split(b"\r\n--", 1)[0]
    return json.loads(raw)


def test_parse_passes_pdf_pages_blocks_and_only_main_content(monkeypatch, tmp_path, capsys):
    seen = []

    def send(url, body, content_type, headers, timeout):
        seen.append({"body": body})
        return {"success": True, "data": {"markdown": "x", "metadata": {}}}

    monkeypatch.setattr(fc, "_send_multipart", send)
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4 x")
    code = _run(["parse", str(pdf), "--pages", "--blocks", "--no-only-main-content", "-p", "firecrawl", "--only"])
    assert code == 0
    opts = _parse_options_from(seen)
    assert opts["parsers"][0]["pages"] is True and opts["parsers"][0]["blocks"] is True
    assert opts["onlyMainContent"] is False


def test_parse_defaults_to_firecrawl_max_pages_estimate(fake_http, tmp_path, capsys):
    docs = []
    for i in range(11):
        doc = tmp_path / f"r{i}.pdf"
        doc.write_bytes(b"%PDF-1.4 x")
        docs.append(str(doc))
    code = _run(["parse", *docs, "-p", "firecrawl", "--only"])
    _, err = capsys.readouterr()
    assert code == 2 and "estimated $0.55" in err and "Re-run with --yes" in err
    assert fake_http.calls == []


def test_parse_estimate_refuses_above_max_cost(fake_http, tmp_path, capsys):
    docs = []
    for i in range(5):
        doc = tmp_path / f"p{i}.html"
        doc.write_text("<p>x</p>", encoding="utf-8")
        docs.append(str(doc))
    code = _run(["parse", *docs, "-p", "firecrawl", "--only", "--max-cost", "0.01"])
    _, err = capsys.readouterr()
    assert code == 2 and "above --max-cost" in err
    assert fake_http.calls == []


def test_parse_estimate_uses_local_pdf_page_count(fake_http, tmp_path):
    pdf = tmp_path / "three.pdf"
    pdf.write_bytes(b"%PDF-1.4 " + b"/Type /Page " * 3 + b"/Type /Pages")
    est = cmd._estimate_parse(["firecrawl"], [str(pdf)], make_args(max_pages=20))
    assert est == pytest.approx(3 * 0.005)


def test_brand_skips_domain_only_provider(fake_http, capsys):
    fake_http.add("POST", "brand/retrieve", {"brand": {"ticker": "ACM"}})
    code = _run(["brand", "ACM", "--by", "ticker", "-p", "firecrawl,context"])
    out, err = capsys.readouterr()
    assert code == 0 and json.loads(out)[0]["provider"] == "context"
    assert len(fake_http.calls) == 1 and "only looks brands up by domain" in err


def test_high_max_cost_without_yes_still_drops_fallback_above_confirmation_threshold():
    a = make_args(max_cost=0.70, yes=False, schema=None, prompt="x")
    urls = [f"https://example.com/{i}" for i in range(25)]
    assert cmd._extract_order_within_allowance(["context", "firecrawl"], urls, a) == ["context"]
    a.yes = True
    assert cmd._extract_order_within_allowance(["context", "firecrawl"], urls, a) == ["context", "firecrawl"]


@pytest.mark.parametrize("value", ["example.com/p", "www.tiktok.com/@nasa/video/1", "https://example.com"])
def test_redact_pii_gives_back_a_swallowed_url(value):
    a = make_args(redact_pii=value, urls=[])
    cmd._unswallow_redact_pii_url(a)
    assert a.urls == [value] and a.redact_pii == "true"
