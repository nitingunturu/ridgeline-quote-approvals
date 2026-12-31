"""Local store for quotes, approvals and the audit log.

This service is not a system of record. SAP is, and nothing here writes to it.
The store holds only the approval workflow state that SAP does not track.
SQLite is fine at 400 RFQs a week; Postgres in production.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    draft_id               TEXT PRIMARY KEY,
    rfq_id                 TEXT NOT NULL,
    customer_id            TEXT NOT NULL,
    routing_status         TEXT NOT NULL,
    workflow_status        TEXT NOT NULL,
    net_total              TEXT NOT NULL,
    effective_discount_pct TEXT NOT NULL,
    approver_id            TEXT,
    flags                  TEXT NOT NULL,
    duplicate_of           TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at   TEXT NOT NULL,
    actor_id      TEXT NOT NULL,
    action        TEXT NOT NULL,
    draft_id      TEXT NOT NULL,
    status_before TEXT,
    status_after  TEXT,
    details       TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_draft ON audit_log(draft_id);
"""


@dataclass
class QuoteRecord:
    draft_id: str
    rfq_id: str
    customer_id: str
    routing_status: str
    workflow_status: str
    net_total: float
    effective_discount_pct: float
    approver_id: str | None
    flags: list[dict]
    duplicate_of: str | None
    created_at: str
    updated_at: str


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    # -- writes -----------------------------------------------------------
    def upsert_quote(self, q, now: datetime, actor_id: str) -> None:
        workflow = "duplicate" if q.status == "duplicate" else "pending_specialist"
        before = self._conn.execute(
            "SELECT workflow_status FROM quotes WHERE draft_id = ?", (q.draft_id,)
        ).fetchone()
        self._conn.execute(
            """INSERT INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(draft_id) DO UPDATE SET
                 routing_status=excluded.routing_status,
                 workflow_status=excluded.workflow_status,
                 net_total=excluded.net_total,
                 effective_discount_pct=excluded.effective_discount_pct,
                 approver_id=excluded.approver_id,
                 flags=excluded.flags,
                 duplicate_of=excluded.duplicate_of,
                 updated_at=excluded.updated_at""",
            (q.draft_id, q.rfq_id, q.customer_id, q.status, workflow,
             str(q.net_total), str(q.effective_discount_pct), q.approver_id,
             json.dumps(q.specialist_review_flags), q.duplicate_of,
             now.isoformat(), now.isoformat()),
        )
        self.record(
            actor_id=actor_id, action="quote_processed", draft_id=q.draft_id,
            status_before=before["workflow_status"] if before else None,
            status_after=workflow, occurred_at=now,
            details={"routing_status": q.status, "approver_id": q.approver_id,
                     "net_total": str(q.net_total),
                     "effective_discount_pct": str(q.effective_discount_pct),
                     "flag_count": len(q.specialist_review_flags)},
        )
        self._conn.commit()

    def set_workflow_status(
        self, draft_id: str, new_status: str, actor_id: str,
        action: str, now: datetime, details: dict | None = None,
    ) -> None:
        row = self._conn.execute(
            "SELECT workflow_status FROM quotes WHERE draft_id = ?", (draft_id,)
        ).fetchone()
        before = row["workflow_status"] if row else None
        self._conn.execute(
            "UPDATE quotes SET workflow_status = ?, updated_at = ? WHERE draft_id = ?",
            (new_status, now.isoformat(), draft_id),
        )
        self.record(actor_id, action, draft_id, before, new_status, now, details)
        self._conn.commit()

    def record(
        self, actor_id: str, action: str, draft_id: str,
        status_before: str | None, status_after: str | None,
        occurred_at: datetime, details: dict[str, Any] | None = None,
    ) -> None:
        self._conn.execute(
            "INSERT INTO audit_log (occurred_at, actor_id, action, draft_id,"
            " status_before, status_after, details) VALUES (?,?,?,?,?,?,?)",
            (occurred_at.isoformat(), actor_id, action, draft_id,
             status_before, status_after, json.dumps(details or {})),
        )
        self._conn.commit()

    # -- reads ------------------------------------------------------------
    def _row(self, r: sqlite3.Row) -> QuoteRecord:
        return QuoteRecord(
            draft_id=r["draft_id"], rfq_id=r["rfq_id"], customer_id=r["customer_id"],
            routing_status=r["routing_status"], workflow_status=r["workflow_status"],
            net_total=float(r["net_total"]),
            effective_discount_pct=float(r["effective_discount_pct"]),
            approver_id=r["approver_id"], flags=json.loads(r["flags"]),
            duplicate_of=r["duplicate_of"], created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def get_quote(self, draft_id: str) -> QuoteRecord | None:
        r = self._conn.execute(
            "SELECT * FROM quotes WHERE draft_id = ?", (draft_id,)
        ).fetchone()
        return self._row(r) if r else None

    def list_quotes(
        self, workflow_status: str | None = None, approver_id: str | None = None
    ) -> list[QuoteRecord]:
        sql, args = "SELECT * FROM quotes", []
        where = []
        if workflow_status:
            where.append("workflow_status = ?"); args.append(workflow_status)
        if approver_id:
            where.append("approver_id = ?"); args.append(approver_id)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY draft_id"
        return [self._row(r) for r in self._conn.execute(sql, args)]

    def audit_for(self, draft_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM audit_log WHERE draft_id = ? ORDER BY id", (draft_id,)
        )
        return [
            {**dict(r), "details": json.loads(r["details"] or "{}")} for r in rows
        ]
