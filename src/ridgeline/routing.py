"""Approval tier selection and approver resolution.

Both are driven entirely by rules.yaml. Adding a tier or moving a threshold is
a config edit.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .reporting import Approver, ReportingSnapshot


@dataclass(frozen=True)
class Routing:
    tier: str
    approver_id: str | None
    approver_role: str | None
    resolved_via_backup_of: str | None = None
    note: str | None = None


def select_tier(
    rules: dict,
    effective_discount_pct: Decimal,
    net_total: Decimal,
    has_unknown_part: bool = False,
) -> dict:
    """First tier whose conditions all hold. Tiers are ordered least to most senior.

    Thresholds are compared against the effective discount as reported (two
    decimals) so the published number always justifies the tier it produced.

    An unknown part counts as 0 in the totals, so they cannot show that a quote
    is small enough to need no approver. Tiers without one are skipped.
    """
    for tier in rules["tiers"]:
        if has_unknown_part and tier.get("approver_role") is None:
            continue
        when = tier.get("when") or {}
        max_disc = when.get("max_effective_discount_pct")
        max_net = when.get("max_net_total")
        # "15% or less" is inclusive; "under $25,000" is exclusive.
        if max_disc is not None and effective_discount_pct > Decimal(str(max_disc)):
            continue
        if max_net is not None and net_total >= Decimal(str(max_net)):
            continue
        return tier
    return rules["tiers"][-1]


def resolve_approver(
    snapshot: ReportingSnapshot,
    role: str | None,
    region: str | None,
    day: date,
    max_backup_hops: int,
) -> tuple[Approver | None, str | None, str | None]:
    """Return (approver, id of the person they are backing up, note).

    Backup chains in the approver table are circular, so hops are capped.
    """
    if role is None:
        return None, None, None

    primary = snapshot.find_approver(role, region)
    if primary is None:
        return None, None, f"no approver configured for role {role} in region {region}"

    current, backing_up, hops = primary, None, 0
    while current.is_out(day) and hops < max_backup_hops:
        nxt = snapshot.approvers.get(current.backup_approver_id or "")
        if nxt is None:
            return current, backing_up, f"{current.approver_id} is out and has no backup"
        backing_up, current, hops = current.approver_id, nxt, hops + 1

    note = None
    if current.is_out(day):
        note = f"{current.approver_id} is also out; backup hop limit reached"
    return current, backing_up, note


def route(
    rules: dict,
    snapshot: ReportingSnapshot,
    effective_discount_pct: Decimal,
    net_total: Decimal,
    customer_region: str | None,
    day: date,
    has_unknown_part: bool = False,
) -> Routing:
    tier = select_tier(rules, effective_discount_pct, net_total, has_unknown_part)
    role = tier.get("approver_role")
    regional = tier.get("scope") == "region"
    if role is not None and regional and not customer_region:
        # find_approver reads region None as 'any region', which would hand the
        # quote to whichever manager is first in the file. Leave it unassigned
        # instead; the pipeline keeps it approver_required.
        return Routing(
            tier=tier["name"],
            approver_id=None,
            approver_role=role,
            note=f"customer region unknown, so no {role} can be chosen",
        )
    region = customer_region if regional else None
    approver, backing_up, note = resolve_approver(
        snapshot, role, region, day, rules["approvals"]["max_backup_hops"]
    )
    return Routing(
        tier=tier["name"],
        approver_id=approver.approver_id if approver else None,
        approver_role=role,
        resolved_via_backup_of=backing_up,
        note=note,
    )
