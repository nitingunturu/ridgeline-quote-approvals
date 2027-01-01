"""Turns draft quotes into priced, flagged, routed quotes."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from .config import Settings, load_rules, validate_rules
from .pricing import PricedQuote, price_quote
from .reporting import ReportingSnapshot
from .routing import Routing, route
from .stock import StockClient, StockReading, StockState


@dataclass
class ProcessedQuote:
    draft_id: str
    rfq_id: str
    customer_id: str
    status: str                      # specialist_only | approver_required | duplicate
    net_total: Decimal
    effective_discount_pct: Decimal
    approver_id: str | None
    specialist_review_flags: list[dict] = field(default_factory=list)
    duplicate_of: str | None = None
    routing: Routing | None = None
    priced: PricedQuote | None = None

    def to_output(self) -> dict[str, Any]:
        """Deliverable 1 shape. Order of keys matches the spec."""
        return {
            "draft_id": self.draft_id,
            "status": self.status,
            "net_total": float(self.net_total),
            "effective_discount_pct": float(self.effective_discount_pct),
            "approver_id": self.approver_id,
            "specialist_review_flags": self.specialist_review_flags,
            "duplicate_of": self.duplicate_of,
        }


def _signature(draft: dict) -> tuple:
    return (
        draft["rfq_id"],
        tuple(sorted((l["part_number"], l["quantity"]) for l in draft["lines"])),
    )


def collect_flags(
    draft: dict,
    priced: PricedQuote,
    stock: dict[str, StockReading],
    snapshot: ReportingSnapshot,
    rules: dict,
    now: datetime,
) -> list[dict]:
    """Everything a quote specialist must look at before the quote moves on."""
    cfg = rules["specialist_review"]
    flags: list[dict] = []

    if snapshot.export_age_hours > cfg["max_reporting_export_age_hours"]:
        flags.append({
            "line": None,
            "reason": f"reporting export {snapshot.export_age_hours:.0f}h old, "
                      f"over the {cfg['max_reporting_export_age_hours']}h limit",
        })

    by_line = {l.line: l for l in priced.lines}
    for raw in draft["lines"]:
        n = raw["line"]
        pl = by_line.get(n)

        if raw.get("extraction_confidence") is not None:
            conf = raw["extraction_confidence"]
            if conf < cfg["min_extraction_confidence"]:
                flags.append({"line": n, "reason": f"extraction confidence {conf:.2f}"})

        if pl is None or pl.price_source == "unknown":
            flags.append({"line": n, "reason": "part not found in the product master"})
            continue

        if cfg["flag_expired_contract"] and pl.expired_contract_to:
            flags.append({
                "line": n,
                "reason": f"contract price expired {pl.expired_contract_to}, using list price",
            })

        if pl.product_status and pl.product_status != "active":
            flags.append({"line": n, "reason": f"part is {pl.product_status}"})

        reading = stock.get(pl.part_number)
        if reading is None or reading.state is StockState.UNAVAILABLE:
            flags.append({"line": n, "reason": "stock unavailable after retries"})
            continue
        if reading.state is StockState.NOT_FOUND:
            flags.append({"line": n, "reason": "part not found in the stock API"})
            continue

        age = reading.age_hours(now)
        if age is not None and age > cfg["max_stock_age_hours"]:
            flags.append({
                "line": n,
                "reason": f"stock reading {age:.0f}h old, over the {cfg['max_stock_age_hours']}h limit",
            })
        if cfg["flag_zero_stock"] and reading.total == 0:
            flags.append({"line": n, "reason": "out of stock in all warehouses"})
        elif cfg["flag_insufficient_stock"] and reading.total < pl.quantity:
            flags.append({
                "line": n,
                "reason": f"only {reading.total} available across warehouses, {pl.quantity} requested",
            })

    return flags


class QuotePipeline:
    def __init__(self, settings: Settings, stock_client: StockClient, rules: dict | None = None):
        self.settings = settings
        self.rules = (
            validate_rules(rules) if rules is not None else load_rules(settings.rules_path)
        )
        self.snapshot = ReportingSnapshot(settings.reporting_db_path, settings.now)
        self.stock_client = stock_client

    def process(self, drafts: list[dict]) -> list[ProcessedQuote]:
        now = self.settings.now
        day = now.date()
        window = timedelta(hours=self.rules["duplicates"]["window_hours"])
        baseline = self.rules["pricing"]["discount_baseline"]

        all_parts = [l["part_number"] for d in drafts for l in d["lines"]]
        stock = self.stock_client.fetch(all_parts)

        seen: list[tuple[str, tuple, datetime]] = []
        results: list[ProcessedQuote] = []

        for draft in drafts:
            created = datetime.fromisoformat(draft["created_at"])
            priced = price_quote(draft, self.snapshot, now)
            eff = priced.effective_discount_pct(baseline)
            flags = collect_flags(draft, priced, stock, self.snapshot, self.rules, now)

            sig = _signature(draft)
            original = next(
                (did for did, s, ts in seen if s == sig and abs(created - ts) <= window),
                None,
            )
            seen.append((draft["draft_id"], sig, created))

            customer = self.snapshot.customers.get(draft["customer_id"])
            if customer is None:
                flags.append({
                    "line": None,
                    "reason": f"customer {draft['customer_id']} not found in the customer master",
                })
            routing = route(
                self.rules, self.snapshot, eff, priced.net_total,
                customer.region if customer else None, day,
                has_unknown_part=priced.has_unknown_part,
            )
            if routing.note:
                flags.append({"line": None, "reason": routing.note})

            if original is not None:
                # Rule 11: do not create a second approval request.
                status, approver = "duplicate", None
            elif routing.approver_role is None:
                # Decided by the tier, not by whether a person was found: a
                # quote that needs a manager still needs one when the lookup
                # fails. It then stays approver_required with no approver_id
                # and a flag saying why.
                status, approver = "specialist_only", None
            else:
                status, approver = "approver_required", routing.approver_id

            results.append(
                ProcessedQuote(
                    draft_id=draft["draft_id"],
                    rfq_id=draft["rfq_id"],
                    customer_id=draft["customer_id"],
                    status=status,
                    net_total=priced.net_total,
                    effective_discount_pct=eff,
                    approver_id=approver,
                    specialist_review_flags=flags,
                    duplicate_of=original,
                    routing=routing,
                    priced=priced,
                )
            )
        return results


def load_drafts(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload["drafts"] if isinstance(payload, dict) else payload
