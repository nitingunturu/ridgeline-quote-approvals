"""Review and approval API.

Access control is a user id in the X-User-Id header, resolved against the
approver table from the reporting export. That is deliberately the simplest
thing that enforces the rule; production notes are in the README.
"""
import json
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException

from .config import Settings, load_rules
from .pipeline import QuotePipeline, load_drafts
from .reporting import Approver
from .stock import FixtureStockClient, StockClient
from .store import Store

SPECIALIST_ROLE = "quote_specialist"


def build_app(settings: Optional[Settings] = None, offline: bool = False) -> FastAPI:
    settings = settings or Settings.from_env()
    rules = load_rules(settings.rules_path)
    store = Store(settings.store_path)

    if offline:
        fixture = json.loads(
            (settings.drafts_path.parent / "stock_fixture.json").read_text(encoding="utf-8")
        )
        client = FixtureStockClient(fixture)
    else:
        cfg = rules["stock_api"]
        client = StockClient(
            settings.stock_api_url,
            timeout_seconds=cfg["timeout_seconds"],
            max_attempts=cfg["max_attempts"],
            backoff_seconds=cfg["backoff_seconds"],
            batch_size=cfg["batch_size"],
        )

    pipeline = QuotePipeline(settings, client, rules)
    app = FastAPI(title="Ridgeline Quote Approvals", version="1.0.0")

    def current_user(x_user_id: Optional[str] = Header(default=None)) -> Approver:
        if not x_user_id:
            raise HTTPException(401, "X-User-Id header is required")
        user = pipeline.snapshot.approvers.get(x_user_id)
        if user is None:
            raise HTTPException(401, f"unknown user {x_user_id}")
        return user

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "rules_version": rules["version"],
            "discount_baseline": rules["pricing"]["discount_baseline"],
            "reporting_export_age_hours": round(pipeline.snapshot.export_age_hours, 1),
        }

    @app.post("/process")
    def process(user: Approver = Depends(current_user)) -> dict:
        """Ingest the sample drafts. In production this is called by the
        extraction team's service, one draft at a time."""
        drafts = load_drafts(settings.drafts_path)
        results = pipeline.process(drafts)
        for q in results:
            store.upsert_quote(q, datetime.now(timezone.utc), user.approver_id)
        return {"processed": len(results)}

    @app.get("/quotes")
    def list_quotes(
        status: Optional[str] = None,
        mine: bool = False,
        user: Approver = Depends(current_user),
    ) -> list[dict]:
        rows = store.list_quotes(
            workflow_status=status,
            approver_id=user.approver_id if mine else None,
        )
        return [r.__dict__ for r in rows]

    @app.get("/quotes/{draft_id}")
    def get_quote(draft_id: str, user: Approver = Depends(current_user)) -> dict:
        row = store.get_quote(draft_id)
        if row is None:
            raise HTTPException(404, f"unknown quote {draft_id}")
        return {**row.__dict__, "audit": store.audit_for(draft_id)}

    def _decide(draft_id: str, user: Approver, approve: bool, reason: str | None) -> dict:
        row = store.get_quote(draft_id)
        if row is None:
            raise HTTPException(404, f"unknown quote {draft_id}")

        if row.workflow_status == "duplicate":
            raise HTTPException(409, f"{draft_id} is a duplicate of {row.duplicate_of}")
        if row.workflow_status in ("approved", "rejected"):
            raise HTTPException(409, f"{draft_id} is already {row.workflow_status}")

        if row.workflow_status == "pending_specialist":
            if user.role != SPECIALIST_ROLE:
                raise HTTPException(403, "a quote specialist signs off first")
            if row.routing_status == "specialist_only":
                nxt = "approved"
            elif approve and row.approver_id is None:
                # Moving it on would leave it pending_approver with nobody
                # able to act on it. The specialist can still reject it.
                raise HTTPException(
                    409,
                    f"{draft_id} needs an approver but none could be resolved; "
                    "fix the customer or approver record and reprocess",
                )
            else:
                nxt = "pending_approver"
        elif row.workflow_status == "pending_approver":
            if user.approver_id != row.approver_id:
                raise HTTPException(
                    403, f"{draft_id} is routed to {row.approver_id}"
                )
            nxt = "approved"
        else:
            raise HTTPException(409, f"cannot act on status {row.workflow_status}")

        if not approve:
            nxt = "rejected"

        store.set_workflow_status(
            draft_id, nxt, user.approver_id,
            "approve" if approve else "reject",
            datetime.now(timezone.utc),
            {"role": user.role, "reason": reason},
        )
        return {"draft_id": draft_id, "status": nxt, "actor": user.approver_id}

    @app.post("/quotes/{draft_id}/approve")
    def approve(
        draft_id: str,
        reason: Optional[str] = None,
        user: Approver = Depends(current_user),
    ) -> dict:
        return _decide(draft_id, user, True, reason)

    @app.post("/quotes/{draft_id}/reject")
    def reject(
        draft_id: str,
        reason: Optional[str] = None,
        user: Approver = Depends(current_user),
    ) -> dict:
        return _decide(draft_id, user, False, reason)

    app.state.store = store
    app.state.pipeline = pipeline
    return app


app = build_app(offline=True)
