"""Pricing from the reporting database.

Contract price wins when one is valid today, otherwise list price. An expired
contract falls back to list and flags the line. The service never invents or
adjusts a price.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from .reporting import ReportingSnapshot

CENTS = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENTS, rounding=ROUND_HALF_UP)


@dataclass
class PricedLine:
    line: int
    part_number: str
    quantity: int
    list_price: Decimal | None
    unit_price: Decimal | None
    price_source: str           # contract | list | unknown
    extended_list: Decimal
    extended_base: Decimal      # before the proposed discount
    extended_net: Decimal       # after the proposed discount
    expired_contract_to: str | None = None
    product_status: str | None = None


@dataclass
class PricedQuote:
    lines: list[PricedLine]
    discount_pct: Decimal
    list_total: Decimal
    base_total: Decimal
    net_total: Decimal

    @property
    def has_unknown_part(self) -> bool:
        """True when a line has no price, so every total here is understated."""
        return any(l.price_source == "unknown" for l in self.lines)

    def effective_discount_pct(self, baseline: str) -> Decimal:
        """Policy rule 6: 1 - (net total / total at the baseline price).

        baseline 'list' is the policy as written. 'contract' measures only the
        discretionary discount granted on top of the customer's entitled price.
        """
        # An unrecognised baseline must not silently mean 'contract': that
        # gives a lower discount and so less escalation.
        if baseline == "list":
            denominator = self.list_total
        elif baseline == "contract":
            denominator = self.base_total
        else:
            raise ValueError(f"unknown discount baseline {baseline!r}")
        if denominator == 0:
            return Decimal("0.00")
        pct = (Decimal(1) - (self.net_total / denominator)) * 100
        return pct.quantize(CENTS, rounding=ROUND_HALF_UP)


def price_quote(
    draft: dict, snapshot: ReportingSnapshot, now: datetime
) -> PricedQuote:
    day = now.date()
    customer_id = draft["customer_id"]
    discount = Decimal(str(draft.get("proposed_discount_pct", 0))) / 100
    lines: list[PricedLine] = []

    for raw in draft["lines"]:
        pn, qty = raw["part_number"], Decimal(raw["quantity"])
        product = snapshot.products.get(pn)
        if product is None:
            lines.append(
                PricedLine(raw["line"], pn, int(qty), None, None, "unknown",
                           Decimal(0), Decimal(0), Decimal(0))
            )
            continue

        list_price = product.list_price
        valid, expired = snapshot.contract_for(customer_id, pn, day)
        unit = valid.price if valid else list_price
        source = "contract" if valid else "list"

        lines.append(
            PricedLine(
                line=raw["line"],
                part_number=pn,
                quantity=int(qty),
                list_price=list_price,
                unit_price=unit,
                price_source=source,
                extended_list=list_price * qty,
                extended_base=unit * qty,
                extended_net=unit * qty * (Decimal(1) - discount),
                expired_contract_to=expired.valid_to.isoformat() if expired else None,
                product_status=product.status,
            )
        )

    return PricedQuote(
        lines=lines,
        discount_pct=discount * 100,
        list_total=sum((l.extended_list for l in lines), Decimal(0)),
        base_total=sum((l.extended_base for l in lines), Decimal(0)),
        net_total=money(sum((l.extended_net for l in lines), Decimal(0))),
    )
