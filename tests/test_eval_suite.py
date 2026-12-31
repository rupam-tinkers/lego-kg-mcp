"""Every case of eval_suite.py gives the expected verdict and matches the saved baseline."""

import json
from collections import Counter

import pytest
from rdflib import RDF, SH

import server
from eval_suite import BASELINE, CASES, evaluate

SAVED = {r["case"]: r for r in json.loads(BASELINE.read_text())["results"]}


@pytest.fixture(autouse=True)
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "OUTPUT_DIR", tmp_path)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_case_matches_the_baseline(case):
    if case.physics and server.assembler is None:
        pytest.skip("bricknet / brickagent not installed")
    result = evaluate(case)
    assert result["correct"], result
    assert result == SAVED[case.name], "Run tests/eval_suite.py --update-baseline if this change is wanted."


def test_baseline_has_the_same_cases():
    assert list(SAVED) == [c.name for c in CASES]
    assert Counter(c.group for c in CASES) == {"spike": 15, "kits": 8}


def test_every_shacl_rule_has_a_case():
    rules = {str(s).rsplit("#", 1)[-1] for s in server.KG.shapes.subjects(RDF.type, SH.NodeShape)}
    assert rules <= {reason for c in CASES for reason in c.reasons}


def test_a_broken_rule_is_noticed(monkeypatch):
    """A server that accepts everything must score badly."""
    case = next(c for c in CASES if c.name == "motor_on_one_pin")

    def careless(tool, **arguments):
        return {"ok": True} if tool == "load_inventory" else {"conforms": True, "violations": []}

    assert evaluate(case, careless)["correct"] is False
