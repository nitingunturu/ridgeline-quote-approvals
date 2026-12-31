"""Read-only access to the nightly reporting export.

The export is a snapshot of SAP taken at 02:00 Central. This module never
writes to it, and nothing in the service writes to SAP.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path


@dataclass(frozen=True)
class Product:
    part_number: str
    description: str
    list_price: Decimal
    status: str
    replaced_by: str | None
    primary_warehouse: str


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str
    region: str
    pricing_tier: str


@dataclass(frozen=True)
class ContractPrice:
    customer_id: str
    part_number: str
    price: Decimal
    valid_from: date
    valid_to: date

    def valid_on(self, day: date) -> bool:
        return self.valid_from <= day <= self.valid_to


@dataclass(frozen=True)
class Approver:
    approver_id: str
    name: str
    role: str
    region: str
    backup_approver_id: str | None
    out_of_office_from: date | None
    out_of_office_to: date | None

    def is_out(self, day: date) -> bool:
        if not self.out_of_office_from or not self.out_of_office_to:
            return False
        return self.out_of_office_from <= day <= self.out_of_office_to


def _rows(base: Path, name: str) -> list[dict[str, str]]:
    with (base / name).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _date(value: str) -> date | None:
    return date.fromisoformat(value) if value else None


class ReportingSnapshot:
    """Everything loaded from the nightly export, plus its age."""

    def __init__(self, base: Path, now: datetime):
        self.base = base
        self.now = now

        self.products = {
            r["part_number"]: Product(
                part_number=r["part_number"],
                description=r["description"],
                list_price=Decimal(r["list_price"]),
                status=r["status"],
                replaced_by=r["replaced_by"] or None,
                primary_warehouse=r["primary_warehouse"],
            )
            for r in _rows(base, "products.csv")
        }
        self.customers = {
            r["customer_id"]: Customer(
                r["customer_id"], r["name"], r["region"], r["pricing_tier"]
            )
            for r in _rows(base, "customers.csv")
        }
        self.approvers = {
            r["approver_id"]: Approver(
                approver_id=r["approver_id"],
                name=r["name"],
                role=r["role"],
                region=r["region"],
                backup_approver_id=r["backup_approver_id"] or None,
                out_of_office_from=_date(r["out_of_office_from"]),
                out_of_office_to=_date(r["out_of_office_to"]),
            )
            for r in _rows(base, "approvers.csv")
        }

        self._contracts: dict[tuple[str, str], list[ContractPrice]] = {}
        for r in _rows(base, "contract_prices.csv"):
            cp = ContractPrice(
                customer_id=r["customer_id"],
                part_number=r["part_number"],
                price=Decimal(r["contract_price"]),
                valid_from=date.fromisoformat(r["valid_from"]),
                valid_to=date.fromisoformat(r["valid_to"]),
            )
            self._contracts.setdefault((cp.customer_id, cp.part_number), []).append(cp)

        meta = json.loads((base / "export_metadata.json").read_text(encoding="utf-8"))
        self.exported_at = datetime.fromisoformat(meta["exported_at"])

    @property
    def export_age_hours(self) -> float:
        return (self.now - self.exported_at).total_seconds() / 3600

    def contract_for(
        self, customer_id: str, part_number: str, day: date
    ) -> tuple[ContractPrice | None, ContractPrice | None]:
        """Return (valid contract price, most recently expired contract price)."""
        rows = self._contracts.get((customer_id, part_number), [])
        valid = next((c for c in rows if c.valid_on(day)), None)
        expired = None
        if not valid and rows:
            expired = max(rows, key=lambda c: c.valid_to)
        return valid, expired

    def find_approver(self, role: str, region: str | None) -> Approver | None:
        for a in self.approvers.values():
            if a.role != role:
                continue
            if region is None or a.region in (region, "ALL"):
                return a
        return None
