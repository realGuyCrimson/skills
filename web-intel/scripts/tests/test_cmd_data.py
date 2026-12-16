import json

import pytest

from wintel.commands import main
from wscore.core import ProviderError

EXA_SEARCH = "api.exa.ai/search"
PAR_TASK = "api.parallel.ai/v1/tasks/runs"
FC_PAPER = "api.firecrawl.dev/v2/search/research/papers"

PAPER = {
    "title": "Attention Is All You Need",
    "authors": [{"name": "Vaswani, A"}, {"name": "Shazeer, N"}],
    "year": 2017,
    "venue": "NeurIPS",
    "citationCount": 120000,
    "doi": "10.48550/arXiv.1706.03762",
}
EXA_PAPER = {"url": "https://arxiv.org/abs/1706.03762", "publishedDate": "2017-06-12",
             "highlights": ["We propose the Transformer."],
             "entities": [{"type": "publication", "properties": PAPER}]}


def call(argv):
    try:
        main(argv)
    except SystemExit as e:
        return e.code
    return 0


# ---------------------------------------------------------------- scholar search


def test_scholar_search_text_layout(fake_http, capsys):
    fake_http.add("POST", EXA_SEARCH, {"results": [EXA_PAPER]})
    code = call(["scholar", "search", "transformers", "-p", "exa", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    assert "1. Attention Is All You Need" in out
    assert "Vaswani, A, Shazeer, N" in out
    assert "2017" in out and "NeurIPS" in out and "120000 citations" in out
    assert "url: https://arxiv.org/abs/1706.03762" in out
    assert "doi: 10.48550/arXiv.1706.03762" in out
    assert "We propose the Transformer." in out
    assert "# scholar via exa" in err
    assert "via exa" not in out


def test_scholar_search_request_filters(fake_http, capsys):
    fake_http.add("POST", EXA_SEARCH, {"results": [EXA_PAPER]})
    code = call(["scholar", "search", "transformers", "-n", "3", "--since", "2020-01-01",
                 "--sort", "relevance", "-p", "exa", "--only"])
    assert code == 0
    body = fake_http.calls[0]["body"]
    assert body["query"] == "transformers"
    assert body["numResults"] == 3
    assert body["category"] == "publication"
    assert body["startPublishedDate"].startswith("2020-01-01")


def test_scholar_search_categories_note(fake_http, capsys):
    fake_http.add("POST", EXA_SEARCH, {"results": [EXA_PAPER]})
    code = call(["scholar", "search", "transformers", "--categories", "cs.CL", "-p", "exa", "--only"])
    _, err = capsys.readouterr()
    assert code == 0
    assert "categories are only sent to the firecrawl research index" in err
    assert "categories" not in fake_http.calls[0]["body"]


def test_scholar_search_json_envelope(fake_http, capsys):
    fake_http.add("POST", EXA_SEARCH, {"results": [EXA_PAPER]})
    code = call(["scholar", "search", "transformers", "--json", "-p", "exa", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    env = json.loads(out)
    assert env["op"] == "scholar" and env["ok"] is True and env["provider"] == "exa"
    assert env["data"]["results"][0]["title"] == "Attention Is All You Need"
    assert "# scholar via exa" in err


def test_scholar_search_out_writes_records(fake_http, capsys, tmp_path):
    fake_http.add("POST", EXA_SEARCH, {"results": [EXA_PAPER]})
    dest = tmp_path / "papers.json"
    code = call(["scholar", "search", "transformers", "--out", str(dest), "-p", "exa", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    rows = json.loads(dest.read_text(encoding="utf-8"))
    assert isinstance(rows, list) and rows[0]["doi"] == "10.48550/arXiv.1706.03762"
    assert out.strip() == ""
    assert f"# wrote {dest}" in err


def test_scholar_search_empty_query_exits_1(fake_http, capsys):
    code = call(["scholar", "search", "  "])
    out, err = capsys.readouterr()
    assert code == 1
    assert "needs a query" in err
    assert fake_http.calls == []


def test_scholar_search_all_failed_exits_2(fake_http, capsys):
    fake_http.add("POST", EXA_SEARCH, ProviderError("http", "boom", 500))
    code = call(["scholar", "search", "transformers", "-p", "exa", "--only"])
    out, err = capsys.readouterr()
    assert code == 2
    assert "ALL PROVIDERS FAILED" in err
    assert "ALL PROVIDERS FAILED" not in out


# ---------------------------------------------------------------- scholar read


READ_REPLY = {"paper": {"title": "Deep Residual Learning", "authors": ["He, K"], "createdDate": "2016-06-01",
                        "ids": {"doi": "10.1109/CVPR.2016.90"}},
              "passages": [{"text": "We present a residual learning framework."}, {"text": "Results on ImageNet."}]}


def test_scholar_read_text(fake_http, capsys):
    fake_http.add("GET", FC_PAPER, READ_REPLY)
    code = call(["scholar", "read", "doi:10.1109/CVPR.2016.90", "-p", "firecrawl", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    assert "Deep Residual Learning" in out
    assert "We present a residual learning framework." in out
    assert "Results on ImageNet." in out
    assert "# scholar_read via firecrawl" in err
    assert fake_http.calls[0]["params"].get("query") is None


def test_scholar_read_query_passes_k(fake_http, capsys):
    fake_http.add("GET", FC_PAPER, READ_REPLY)
    code = call(["scholar", "read", "doi:10.1/x", "--query", "residual connections", "-n", "2",
                 "-p", "firecrawl", "--only"])
    assert code == 0
    assert fake_http.calls[0]["params"] == {"query": "residual connections", "k": 2}


def test_scholar_read_related_anchors(fake_http, capsys):
    fake_http.add("GET", "/similar", {"results": [EXA_PAPER]})
    code = call(["scholar", "read", "arxiv:1706.03762", "--mode", "citers", "--intent", "vision",
                 "--anchor", "doi:10.1/a", "--anchor", "pmid:123", "-n", "5", "-p", "firecrawl", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    params = fake_http.calls[0]["params"]
    assert params["mode"] == "citers" and params["intent"] == "vision" and params["k"] == 5
    assert params["anchor"] == ["doi:10.1/a", "pmid:123"]
    assert "citers papers for arxiv:1706.03762" in out


def test_scholar_read_related_needs_intent(fake_http, capsys):
    code = call(["scholar", "read", "arxiv:1706.03762", "--mode", "similar"])
    out, err = capsys.readouterr()
    assert code == 1
    assert "--intent" in err
    assert fake_http.calls == []


def test_scholar_read_json(fake_http, capsys):
    fake_http.add("GET", FC_PAPER, READ_REPLY)
    code = call(["scholar", "read", "doi:10.1109/CVPR.2016.90", "--json", "-p", "firecrawl", "--only"])
    out, _ = capsys.readouterr()
    env = json.loads(out)
    assert code == 0
    assert env["op"] == "scholar_read"
    assert env["data"]["passages"][0].startswith("We present")


# ---------------------------------------------------------------- decide


EXA_DECISION = {
    "results": [{"url": "https://a.example/x", "title": "Study X", "highlights": ["evidence"]}],
    "decisions": {"answers": {"decision": {"type": "choice", "choice": "A",
                                           "probabilities": {"A": 0.75, "B": 0.25}}}},
}


def test_decide_text_table(fake_http, capsys):
    fake_http.add("POST", EXA_SEARCH, EXA_DECISION)
    code = call(["decide", "Which plan fits?", "--options", "A,B", "-p", "exa", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    assert "decision: A" in out
    assert "A: 75.0%" in out and "B: 25.0%" in out
    assert "citations:" in out and "https://a.example/x" in out
    assert "# decide via exa" in err
    body = fake_http.calls[0]["body"]
    assert body["decisions"]["questions"]["decision"]["type"] == "choice"
    assert set(body["decisions"]["questions"]["decision"]["criteria"]) == {"A", "B"}


def test_decide_prompt_and_schema(fake_http, capsys):
    reply = {"results": [{"url": "https://a.example/y", "title": "Doc"}],
             "output": {"content": {"size": 3}},
             "decisions": {"answers": {"answerable": {"type": "noul", "noul": 0.9}}}}
    fake_http.add("POST", EXA_SEARCH, reply)
    code = call(["decide", "How many tiers?", "--schema", '{"type":"object","properties":{"size":{"type":"integer"}}}',
                 "--prompt", "prefer the pricing page", "-p", "exa", "--only"])
    out, _ = capsys.readouterr()
    assert code == 0
    body = fake_http.calls[0]["body"]
    assert body["decisions"]["decisionPrompt"] == "prefer the pricing page"
    assert body["outputSchema"]["properties"]["size"]["type"] == "integer"
    assert "answerable: 90.0%" in out
    assert "size: 3" in out


def test_decide_parallel_flat_probabilities(fake_http, capsys):
    fake_http.add("POST", "api.parallel.ai/v1/decisions",
                  {"answers": {"decision": {"type": "choice", "choice": "B", "probabilities": {"A": 0.2, "B": 0.8}}},
                   "citations": [{"title": "C", "url": "https://c.example"}], "mode": "fast"})
    code = call(["decide", "Which vendor?", "--options", "A,B", "--json", "-p", "parallel", "--only"])
    out, _ = capsys.readouterr()
    env = json.loads(out)
    assert code == 0
    assert env["provider"] == "parallel"
    assert env["data"]["decision"] == "B"
    assert env["data"]["probabilities"]["B"] == 0.8


def test_decide_one_option_rejected(fake_http, capsys):
    code = call(["decide", "Which one?", "--options", "A"])
    _, err = capsys.readouterr()
    assert code == 1
    assert "at least two" in err
    assert fake_http.calls == []


def test_decide_requires_question(fake_http, capsys):
    code = call(["decide", " "])
    _, err = capsys.readouterr()
    assert code == 1
    assert "needs a question" in err


# ---------------------------------------------------------------- connector

CONNECTOR_REPLY = {"output": {"content": {"answer": "Two trials matched.", }}}


def test_connector_parallel_results(fake_http, capsys):
    fake_http.add("POST", PAR_TASK, {"run_id": "run-1"})
    fake_http.add("GET", f"{PAR_TASK}/run-1/result", CONNECTOR_REPLY)
    fake_http.add("GET", f"{PAR_TASK}/run-1", {"status": "completed"})
    code = call(["connector", "pubmed", "statin trials", "-p", "parallel", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    assert json.loads(out) == [{"answer": "Two trials matched."}]
    assert "# connector via parallel" in err
    assert "connectors:pubmed" in err
    body = fake_http.calls[0]["body"]
    assert body["advanced_settings"]["data_sources"] == {"free": ["pubmed"]}


def test_connector_json_envelope_and_params(fake_http, capsys, monkeypatch):
    seen = {}

    def stub(a):
        seen.update(vars(a))
        return {"results": [{"n": 1}], "mode": "stub"}

    import wintel.registry as reg
    monkeypatch.setitem(reg.OPS["connector"], "parallel", stub)
    code = call(["connector", "chembl", "aspirin", "--param", "limit=25", "--param", "zdr=true",
                 "--paid", "--alexandria", "-n", "7", "--json", "-p", "parallel", "--only"])
    out, _ = capsys.readouterr()
    env = json.loads(out)
    assert code == 0
    assert env["data"]["results"] == [{"n": 1}]
    assert seen["source"] == "chembl" and seen["query"] == "aspirin" and seen["num"] == 7
    assert seen["params"] == {"limit": 25, "zdr": True, "paid": True}
    assert seen["alexandria"] is True


def test_connector_paid_false_by_default(fake_http):
    fake_http.add("POST", PAR_TASK, {"run_id": "run-1"})
    fake_http.add("GET", f"{PAR_TASK}/run-1/result", CONNECTOR_REPLY)
    fake_http.add("GET", f"{PAR_TASK}/run-1", {"status": "completed"})
    call(["connector", "pubmed", "x", "-p", "parallel", "--only"])
    body = fake_http.calls[0]["body"]
    assert "pay_per_use" not in body["advanced_settings"]["data_sources"]


def test_connector_out_csv(fake_http, capsys, tmp_path):
    fake_http.add("POST", PAR_TASK, {"run_id": "run-1"})
    fake_http.add("GET", f"{PAR_TASK}/run-1/result", {"output": {"content": {"items": [{"name": "a", "count": 2}]}}})
    fake_http.add("GET", f"{PAR_TASK}/run-1", {"status": "completed"})
    dest = tmp_path / "rows.csv"
    code = call(["connector", "pubmed", "x", "--out", str(dest), "-p", "parallel", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    text = dest.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "name,count" and "a,2" in text
    assert out.strip() == ""
    assert f"# wrote {dest}" in err


def test_connector_processor_above_cost_gate_needs_yes(fake_http, capsys, monkeypatch):
    def stub(a):
        return {"results": [{"n": 1}], "mode": "stub"}

    import wintel.registry as reg
    monkeypatch.setitem(reg.OPS["connector"], "parallel", stub)
    code = call(["connector", "pubmed", "x", "--param", "processor=ultra2x", "--max-cost", "1.00",
                 "-p", "parallel", "--only"])
    _, err = capsys.readouterr()
    assert code == 2
    assert "estimated $0.60" in err and "--yes" in err

    code = call(["connector", "pubmed", "x", "--param", "processor=ultra2x", "--max-cost", "1.00", "--yes",
                 "--json", "-p", "parallel", "--only"])
    out, err = capsys.readouterr()
    assert code == 0
    assert json.loads(out)["data"]["results"] == [{"n": 1}]
    assert "estimated cost" in err


def test_connector_alexandria_prefers_firecrawl(fake_http, capsys, monkeypatch):
    calls = []

    def fc(a):
        calls.append("firecrawl")
        return {"results": [{"src": "alex"}], "mode": "alexandria:x/y"}

    def par(a):
        calls.append("parallel")
        return {"results": [{"src": "par"}], "mode": "m"}

    import wintel.registry as reg
    monkeypatch.setitem(reg.OPS["connector"], "firecrawl", fc)
    monkeypatch.setitem(reg.OPS["connector"], "parallel", par)
    code = call(["connector", "pubmed", "x", "--alexandria", "--json"])
    out, _ = capsys.readouterr()
    assert code == 0
    assert calls == ["firecrawl"]
    assert json.loads(out)["provider"] == "firecrawl"


def test_connector_list_prints_free_sources(fake_http, capsys):
    code = call(["connector", "--list"])
    out, _ = capsys.readouterr()
    assert code == 0
    for name in ("pubmed", "clinicaltrials", "chembl", "biorxiv", "npi", "cms"):
        assert name in out
    assert "carbonarc" in out and "--alexandria" in out
    assert fake_http.calls == []


def test_connector_requires_source(fake_http, capsys):
    code = call(["connector", " ", "x"])
    _, err = capsys.readouterr()
    assert code == 1
    assert "needs a source" in err


def test_connector_bad_param(fake_http, capsys):
    code = call(["connector", "pubmed", "x", "--param", "oops"])
    _, err = capsys.readouterr()
    assert code == 1
    assert "expected key=value" in err


def test_connector_requires_query(fake_http, capsys):
    code = call(["connector", "pubmed", " "])
    _, err = capsys.readouterr()
    assert code == 1
    assert "needs a query" in err


def test_connector_all_failed_exits_2(fake_http, capsys):
    fake_http.add("POST", PAR_TASK, ProviderError("http", "no connectors for this org", 422))
    code = call(["connector", "pubmed", "x", "-p", "parallel", "--only"])
    out, err = capsys.readouterr()
    assert code == 2
    assert "ALL PROVIDERS FAILED" in err
    assert "ALL PROVIDERS FAILED" not in out


def test_scholar_common_flags_before_the_action_survive():
    """`wi scholar -p firecrawl --only search x`: the leaf must not reset flags given before the action."""
    import wintel.commands as wc

    parser = wc.build_parser()
    a = parser.parse_args(["scholar", "-p", "firecrawl", "--only", "search", "x"])
    assert a.provider == "firecrawl" and a.only is True
    b = parser.parse_args(["scholar", "--max-cost", "2", "--json", "read", "doi:10.1/x"])
    assert b.max_cost == 2 and b.json is True
    c = parser.parse_args(["scholar", "search", "x", "-p", "exa", "--only"])
    assert c.provider == "exa" and c.only is True


@pytest.mark.parametrize("argv", [["scholar", "search", "-h"], ["scholar", "read", "-h"],
                                  ["decide", "-h"], ["connector", "-h"]])
def test_help_exits_zero(argv, capsys):
    code = call(argv)
    out, _ = capsys.readouterr()
    assert code == 0
    assert "usage:" in out
