"""Pricing from the reporting database, and everything that sends a line to a
specialist before the quote moves on."""
from decimal import Decimal

from ridgeline.pipeline import QuotePipeline


def reasons(q, line=None):
    return [f["reason"] for f in q.specialist_review_flags if f["line"] == line]


def test_contract_price_is_used_when_valid(results):
    q = results["DQ-24103"]
    assert sum(1 for l in q.priced.lines if l.price_source == "contract") == 2


def test_expired_contract_falls_back_to_list_and_flags(results):
    """C1003's contract on RL171482 ended 2025-12-31."""
    q = results["DQ-24107"]
    line = next(l for l in q.priced.lines if l.line == 1)
    assert line.price_source == "list"
    assert any("contract price expired" in r for r in reasons(q, 1))


def test_low_extraction_confidence_is_flagged(results):
    assert any("0.62" in r for r in reasons(results["DQ-24105"], 3))


def test_stale_stock_reading_is_flagged(results):
    """RL107944 was read 50h ago, over the 24h limit."""
    assert any("50h old" in r for r in reasons(results["DQ-24104"], 1))


def test_out_of_stock_everywhere_is_flagged(results):
    assert "out of stock in all warehouses" in reasons(results["DQ-24108"], 1)


def test_part_missing_from_stock_api_is_flagged(results):
    assert "part not found in the stock API" in reasons(results["DQ-24103"], 3)


def test_reporting_export_is_fresh_so_no_quote_level_flag(settings, stock_client, rules, drafts):
    """31.5h old, under the 36h limit. Nothing should be flagged for it."""
    pipeline = QuotePipeline(settings, stock_client, rules)
    assert 31 < pipeline.snapshot.export_age_hours < 32
    for q in pipeline.process(drafts):
        assert not any("reporting export" in f["reason"] for f in q.specialist_review_flags)


def test_stale_export_flags_every_quote(settings, stock_client, rules, drafts):
    """Same run with the limit tightened: the flag must appear on every quote."""
    rules["specialist_review"]["max_reporting_export_age_hours"] = 24
    for q in QuotePipeline(settings, stock_client, rules).process(drafts):
        assert any("reporting export" in f["reason"] for f in q.specialist_review_flags)


def test_effective_discount_is_measured_against_list(results):
    """DQ-24107's rep proposed 12%, but two lines priced off contract push the
    effective discount to 15.38% and over the threshold. This is the behaviour
    the discount_baseline setting exists to make visible."""
    q = results["DQ-24107"]
    assert q.priced.discount_pct == Decimal("12")
    assert q.effective_discount_pct == Decimal("15.38")
