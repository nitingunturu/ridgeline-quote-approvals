"""Bad or missing input must escalate or stop, never quietly lower the bar.

Each test is a case that used to fail open: the quote ended up with less
approval than the policy requires, or with an approver nobody chose.
"""
import copy
import dataclasses
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from ridgeline.api import build_app
from ridgeline.config import RulesError, validate_rules
from ridgeline.pipeline import QuotePipeline
from ridgeline.pricing import PricedQuote
from ridgeline.routing import route
from ridgeline.store import Store


def reasons(q):
    return [f["reason"] for f in q.specialist_review_flags]


def only(drafts, draft_id, **changes):
    draft = copy.deepcopy(next(d for d in drafts if d["draft_id"] == draft_id))
    draft.update(changes)
    return [draft]


# -- unknown customer -------------------------------------------------------

def test_unknown_customer_is_not_routed_to_an_arbitrary_manager(
    settings, stock_client, rules, drafts
):
    """An 18% quote for a customer missing from the export. It used to go to
    U01, the first regional manager in the file, with no flag."""
    pipeline = QuotePipeline(settings, stock_client, rules)
    [q] = pipeline.process(only(drafts, "DQ-24102", customer_id="C9999"))

    assert q.routing.tier == "regional_manager"
    assert q.status == "approver_required"
    assert q.approver_id is None
    assert "customer C9999 not found in the customer master" in reasons(q)
    assert any("customer region unknown" in r for r in reasons(q))


def test_unknown_customer_still_reaches_a_global_approver(settings, rules):
    """The VP tier needs no region, so a missing customer doesn't block it."""
    snapshot = QuotePipeline(settings, None, rules).snapshot
    r = route(rules, snapshot, Decimal("30"), Decimal("1000"), None, settings.now.date())
    assert r.tier == "vp_sales"
    assert r.approver_id == "U05"


# -- no approver for the required tier -------------------------------------

def test_region_without_a_manager_stays_approver_required(
    settings, stock_client, rules, drafts
):
    """An 18% quote in a region with no regional manager. It used to come out
    as specialist_only, so no manager would ever have seen it."""
    pipeline = QuotePipeline(settings, stock_client, rules)
    cust = pipeline.snapshot.customers["C1008"]
    pipeline.snapshot.customers["C1008"] = dataclasses.replace(cust, region="South")

    [q] = pipeline.process(only(drafts, "DQ-24102"))

    assert q.routing.tier == "regional_manager"
    assert q.status == "approver_required"
    assert q.approver_id is None
    assert any("no approver configured for role regional_manager in region South" in r
               for r in reasons(q))


def test_specialist_cannot_send_on_a_quote_with_no_approver(settings, monkeypatch, results):
    """Approving it onward would leave it pending_approver with nobody able to
    act. Refuse instead, but still let the specialist reject it."""
    monkeypatch.setenv("PROCESSING_NOW", settings.now.isoformat())
    monkeypatch.setenv("STORE_PATH", str(settings.store_path))
    client = TestClient(build_app(settings, offline=True))
    client.post("/process", headers={"X-User-Id": "S01"})

    orphan = dataclasses.replace(results["DQ-24102"], approver_id=None)
    Store(settings.store_path).upsert_quote(orphan, datetime.now(timezone.utc), "S01")

    r = client.post("/quotes/DQ-24102/approve", headers={"X-User-Id": "S01"})
    assert r.status_code == 409
    assert "none could be resolved" in r.json()["detail"]

    r = client.post("/quotes/DQ-24102/reject", headers={"X-User-Id": "S01"},
                    params={"reason": "no approver"})
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"


# -- unknown part -----------------------------------------------------------

@pytest.mark.parametrize("unknown_lines", ["one", "all"])
def test_unknown_part_always_requires_an_approver(
    settings, stock_client, rules, drafts, unknown_lines
):
    """DQ-24101 is specialist_only when every part is known. An unknown part
    counts as 0 in the totals, so it used to stay specialist_only however large
    the real quote was."""
    draft = only(drafts, "DQ-24101")
    lines = draft[0]["lines"]
    changed = lines[:1] if unknown_lines == "one" else lines
    for line in changed:
        line["part_number"] = "NO-SUCH-PART"
        line["quantity"] = 100000

    [q] = QuotePipeline(settings, stock_client, rules).process(draft)

    assert q.net_total < 25000
    assert q.status == "approver_required"
    assert q.routing.tier == "regional_manager"
    assert q.approver_id is not None
    flagged = [f["line"] for f in q.specialist_review_flags
               if f["reason"] == "part not found in the product master"]
    assert flagged == [line["line"] for line in changed]


def test_unknown_part_does_not_lower_a_more_senior_tier(settings, rules):
    snapshot = QuotePipeline(settings, None, rules).snapshot
    r = route(rules, snapshot, Decimal("30"), Decimal("1000"), None,
              settings.now.date(), has_unknown_part=True)
    assert r.tier == "vp_sales"


# -- rules.yaml validation --------------------------------------------------

def test_shipped_rules_are_valid(rules):
    assert validate_rules(rules) is rules


def test_typo_in_a_condition_is_refused(rules):
    """'max_effective_discount' instead of 'max_effective_discount_pct' used to
    be ignored, so a 40% discount routed as specialist_only."""
    rules["tiers"][0]["when"] = {"max_effective_discount": 15, "max_net_total": 25000}
    with pytest.raises(RulesError, match="unknown condition 'max_effective_discount'"):
        validate_rules(rules)


def test_typo_in_a_tier_key_is_refused(rules):
    rules["tiers"][1]["scopee"] = rules["tiers"][1].pop("scope")
    with pytest.raises(RulesError, match="unknown key 'scopee'"):
        validate_rules(rules)


def test_reordered_tiers_are_refused(rules):
    """With the catch-all first, a 5% quote used to go to the VP."""
    rules["tiers"].reverse()
    with pytest.raises(RulesError, match="least to most senior"):
        validate_rules(rules)


def test_a_threshold_that_tightens_is_refused(rules):
    rules["tiers"][1]["when"]["max_effective_discount_pct"] = 10
    with pytest.raises(RulesError, match="lower than the tier before it"):
        validate_rules(rules)


def test_last_tier_must_catch_everything(rules):
    rules["tiers"][-1]["when"] = {"max_effective_discount_pct": 50}
    with pytest.raises(RulesError, match="last tier must have no conditions"):
        validate_rules(rules)


def test_last_tier_must_have_an_approver(rules):
    rules["tiers"][-1]["approver_role"] = None
    rules["tiers"][-1].pop("scope")
    with pytest.raises(RulesError, match="last tier must name an approver_role"):
        validate_rules(rules)


def test_approver_tier_needs_a_known_scope(rules):
    rules["tiers"][1]["scope"] = "regional"
    with pytest.raises(RulesError, match="scope is 'regional'"):
        validate_rules(rules)


def test_baseline_typo_is_refused(rules):
    rules["pricing"]["discount_baseline"] = "List"
    with pytest.raises(RulesError, match="discount_baseline is 'List'"):
        validate_rules(rules)


def test_bad_backup_hops_is_refused(rules):
    rules["approvals"]["max_backup_hops"] = "1"
    with pytest.raises(RulesError, match="max_backup_hops"):
        validate_rules(rules)


def test_all_problems_are_reported_together(rules):
    rules["pricing"]["discount_baseline"] = "List"
    rules["tiers"].reverse()
    with pytest.raises(RulesError) as exc:
        validate_rules(rules)
    assert "discount_baseline" in str(exc.value)
    assert "least to most senior" in str(exc.value)


def test_pipeline_refuses_invalid_rules_passed_in_directly(settings, stock_client, rules):
    rules["tiers"].reverse()
    with pytest.raises(RulesError):
        QuotePipeline(settings, stock_client, rules)


def test_effective_discount_refuses_an_unknown_baseline():
    """Anything but 'list' used to mean 'contract', the lower discount."""
    q = PricedQuote([], Decimal("0"), Decimal("100"), Decimal("90"), Decimal("80"))
    assert q.effective_discount_pct("list") == Decimal("20.00")
    assert q.effective_discount_pct("contract") == Decimal("11.11")
    with pytest.raises(ValueError, match="unknown discount baseline"):
        q.effective_discount_pct("List")
