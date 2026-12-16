"""Offline tests for wintel.cmd_extract: `wi extract`, `wi parse`, `wi brand` (command layer, canned replies)."""
from __future__ import annotations

import json

import pytest

from wintel import cmd_extract as cmd
from wintel import i_firecrawl as fc
from wintel.registry import OPS
from wscore.core import ProviderError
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
