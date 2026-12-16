"""write_output: the --json envelope is unwrapped for row-shaped files."""
import csv
import json

from wintel.output import write_output


def test_envelope_data_rows_written_as_csv(tmp_path):
    out = tmp_path / "t.csv"
    write_output({"op": "enrich", "ok": True, "data": [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]}, str(out))
    rows = list(csv.DictReader(out.read_text(encoding="utf-8").splitlines()))
    assert rows == [{"a": "1", "b": "x"}, {"a": "2", "b": "y"}]


def test_envelope_data_rows_written_as_jsonl(tmp_path):
    out = tmp_path / "t.jsonl"
    write_output({"op": "enrich", "data": [{"a": 1}, {"a": 2}]}, str(out))
    assert [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()] == [{"a": 1}, {"a": 2}]


def test_envelope_stays_whole_for_json(tmp_path):
    out = tmp_path / "t.json"
    env = {"op": "enrich", "data": [{"a": 1}]}
    write_output(env, str(out))
    assert json.loads(out.read_text(encoding="utf-8")) == env
