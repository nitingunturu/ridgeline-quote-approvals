"""One test per approval tier, plus the backup approver and a duplicate.

These are the cases named in the brief. Each asserts the tier, the approver
the policy produces, and the number the decision rests on.
"""
from decimal import Decimal


def test_tier_1_specialist_only(results):
    """8% discount, $435 net. Under both thresholds, no manager involved."""
    q = results["DQ-24101"]
    assert q.status == "specialist_only"
    assert q.approver_id is None
    assert q.effective_discount_pct == Decimal("8.00")


def test_tier_2_regional_manager(results):
    """18% discount routes to the regional manager for the customer's region."""
    q = results["DQ-24102"]
    assert q.status == "approver_required"
    assert q.routing.tier == "regional_manager"
    assert q.approver_id == "U01"          # Priya Nair, West
    assert q.effective_discount_pct == Decimal("18.00")


def test_tier_3_vp_sales(results):
    """Over 25% goes to the VP regardless of region."""
    q = results["DQ-24104"]
    assert q.status == "approver_required"
    assert q.routing.tier == "vp_sales"
    assert q.approver_id == "U05"          # Dana Whitfield
    assert q.effective_discount_pct == Decimal("30.00")


def test_net_total_threshold_escalates_a_small_discount(results):
    """5% discount, but $47,652 net. The $25k rule, not the discount, escalates it."""
    q = results["DQ-24106"]
    assert q.status == "approver_required"
    assert q.routing.tier == "regional_manager"
    assert q.effective_discount_pct == Decimal("5.00")
    assert q.net_total >= Decimal("25000")


def test_backup_approver_used_when_primary_is_out(results):
    """U02 (Central) is out 12-16 Oct, so routing falls to his backup U04."""
    q = results["DQ-24106"]
    assert q.approver_id == "U04"
    assert q.routing.resolved_via_backup_of == "U02"


def test_duplicate_is_detected_and_not_re_routed(results):
    """Same rfq_id and same lines, 1.23h apart. No second approval request."""
    q = results["DQ-24110"]
    assert q.status == "duplicate"
    assert q.duplicate_of == "DQ-24102"
    assert q.approver_id is None


def test_boundary_just_over_fifteen_percent(results):
    """15.38% is over the threshold. Rounding this to 15 would wrongly keep it
    with the specialist, so the comparison runs on the reported value."""
    q = results["DQ-24107"]
    assert q.effective_discount_pct == Decimal("15.38")
    assert q.status == "approver_required"
