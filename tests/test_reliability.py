"""Retries, exhaustion, roles, and the configurability of the rule set."""
import urllib.error
from decimal import Decimal

import pytest

from ridgeline.pipeline import QuotePipeline
from ridgeline.stock import StockClient, StockState


class _Boom:
    """Stands in for urlopen. Always 503."""

    def __init__(self):
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        raise urllib.error.HTTPError("http://x", 503, "Service Unavailable", {}, None)


def test_stock_calls_are_retried_then_marked_unavailable(monkeypatch):
    boom = _Boom()
    monkeypatch.setattr("urllib.request.urlopen", boom)
    slept = []
    client = StockClient(
        "http://x", max_attempts=3, backoff_seconds=[0.1, 0.2, 0.4],
        sleep=slept.append,
    )

    readings = client.fetch(["RL104165"])

    assert boom.calls == 3                      # retried, not given up on
    assert slept == [0.1, 0.2]                  # backoff between attempts
    assert readings["RL104165"].state is StockState.UNAVAILABLE


def test_unavailable_stock_flags_the_quote_rather_than_blocking_it(
    settings, rules, drafts, monkeypatch
):
    monkeypatch.setattr("urllib.request.urlopen", _Boom())
    client = StockClient("http://x", max_attempts=2, backoff_seconds=[0], sleep=lambda _: None)
    results = QuotePipeline(settings, client, rules).process(drafts)

    assert all(q.status in ("specialist_only", "approver_required", "duplicate") for q in results)
    assert any(
        "stock unavailable after retries" in f["reason"]
        for q in results for f in q.specialist_review_flags
    )


def test_a_404_is_not_retried(monkeypatch):
    """A part the API does not know is a permanent answer, not a transient one."""
    calls = {"n": 0}

    def fake(*a, **k):
        calls["n"] += 1
        raise urllib.error.HTTPError("http://x", 404, "Not Found", {}, None)

    monkeypatch.setattr("urllib.request.urlopen", fake)
    client = StockClient("http://x", max_attempts=3, sleep=lambda _: None)
    client.fetch(["NOPE"])
    assert calls["n"] == 1


def test_thresholds_are_configuration_not_code(settings, stock_client, rules, drafts):
    """Raising the specialist ceiling to 20% takes DQ-24102 off the manager's
    queue with no code change."""
    rules["tiers"][0]["when"]["max_effective_discount_pct"] = 20
    results = {q.draft_id: q for q in QuotePipeline(settings, stock_client, rules).process(drafts)}
    assert results["DQ-24102"].status == "specialist_only"
    assert results["DQ-24104"].status == "approver_required"   # 30% still escalates


def test_contract_baseline_removes_an_escalation(settings, stock_client, rules, drafts):
    """The decision that matters most, as a test. Measuring the discount against
    the price the customer is already entitled to drops DQ-24107 to the
    specialist and DQ-24103 from the VP to a regional manager."""
    rules["pricing"]["discount_baseline"] = "contract"
    results = {q.draft_id: q for q in QuotePipeline(settings, stock_client, rules).process(drafts)}

    assert results["DQ-24107"].status == "specialist_only"
    assert results["DQ-24107"].effective_discount_pct == Decimal("12.00")
    assert results["DQ-24103"].routing.tier == "regional_manager"
