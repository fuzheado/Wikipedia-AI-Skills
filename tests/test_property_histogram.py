"""Tests for scripts/property-histogram.py — the property value histogram helper.

The script answers "what values does this property actually take?" against the
right dataset (Commons SDC vs Wikidata). These tests cover query building,
result parsing and label resolution without touching the network.
"""
import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location(
    "property_histogram", REPO_ROOT / "scripts" / "property-histogram.py")
ph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ph)


def test_histogram_sql_targets_the_property_and_limit():
    q = ph.histogram_sql("P6216", 15)
    assert "wdt:P6216" in q and "LIMIT 15" in q
    assert "GROUP BY ?q" in q and "ORDER BY DESC (?count)" in q


def test_histogram_parses_counts(monkeypatch):
    monkeypatch.setattr(ph, "_get", lambda url: {"results": {"bindings": [
        {"q": {"value": "http://www.wikidata.org/entity/Q50423863"},
         "count": {"value": "87419370"}},
        {"q": {"value": "http://www.wikidata.org/entity/Q19652"},
         "count": {"value": "33802972"}}]}})
    rows = ph.histogram("P6216", "commons", 10)
    assert rows == [("Q50423863", 87419370), ("Q19652", 33802972)]


def test_fetch_labels_falls_back_to_mul(monkeypatch):
    monkeypatch.setattr(ph, "_get", lambda url: {"entities": {
        "Q42": {"labels": {"en": {"value": "Douglas Adams"}}},
        "Q19652": {"labels": {"mul": {"value": "public domain"}}}}})
    monkeypatch.setattr(ph.time, "sleep", lambda *_: None)
    labels = ph.fetch_labels(["Q42", "Q19652"])
    assert labels["Q42"] == "Douglas Adams"
    assert labels["Q19652"] == "public domain"


def test_main_json_output(monkeypatch):
    monkeypatch.setattr(ph, "histogram", lambda p, d, n: [("Q50423863", 87419370)])
    monkeypatch.setattr(ph, "fetch_labels", lambda ids: {"Q50423863": "copyrighted"})
    captured = {}

    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ph.main(["--property", "P6216", "--dataset", "commons", "--json"])
    captured = json.loads(buf.getvalue())
    assert rc == 0
    assert captured["P6216"][0] == {"qid": "Q50423863", "count": 87419370,
                                    "label": "copyrighted"}


def test_requires_a_property_argument():
    import pytest
    with pytest.raises(SystemExit):
        ph.main([])
