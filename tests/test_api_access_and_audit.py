"""Role-based access on the review API, and the audit trail behind it."""
import pytest
from fastapi.testclient import TestClient

from ridgeline.api import build_app


@pytest.fixture
def client(settings, monkeypatch):
    monkeypatch.setenv("PROCESSING_NOW", settings.now.isoformat())
    monkeypatch.setenv("STORE_PATH", str(settings.store_path))
    app = build_app(settings, offline=True)
    c = TestClient(app)
    c.post("/process", headers={"X-User-Id": "S01"})
    return c


def h(user):
    return {"X-User-Id": user}


def test_anonymous_requests_are_rejected(client):
    assert client.get("/quotes").status_code == 401


def test_unknown_user_is_rejected(client):
    assert client.get("/quotes", headers=h("NOBODY")).status_code == 401


def test_specialist_signs_off_first_on_an_escalated_quote(client):
    r = client.post("/quotes/DQ-24102/approve", headers=h("S01"))
    assert r.status_code == 200
    assert r.json()["status"] == "pending_approver"


def test_manager_cannot_approve_before_the_specialist(client):
    r = client.post("/quotes/DQ-24102/approve", headers=h("U01"))
    assert r.status_code == 403


def test_only_the_routed_approver_can_approve(client):
    client.post("/quotes/DQ-24102/approve", headers=h("S01"))
    assert client.post("/quotes/DQ-24102/approve", headers=h("U03")).status_code == 403
    assert client.post("/quotes/DQ-24102/approve", headers=h("U01")).status_code == 200


def test_specialist_only_quote_is_final_after_the_specialist(client):
    r = client.post("/quotes/DQ-24101/approve", headers=h("S01"))
    assert r.json()["status"] == "approved"


def test_a_duplicate_cannot_be_approved(client):
    r = client.post("/quotes/DQ-24110/approve", headers=h("S01"))
    assert r.status_code == 409


def test_a_quote_cannot_be_approved_twice(client):
    client.post("/quotes/DQ-24101/approve", headers=h("S01"))
    assert client.post("/quotes/DQ-24101/approve", headers=h("S01")).status_code == 409


def test_every_action_is_audited_with_before_and_after(client):
    client.post("/quotes/DQ-24102/approve", headers=h("S01"))
    client.post("/quotes/DQ-24102/approve", headers=h("U01"))

    audit = client.get("/quotes/DQ-24102", headers=h("S01")).json()["audit"]
    actions = [(a["actor_id"], a["action"], a["status_before"], a["status_after"]) for a in audit]

    assert actions == [
        ("S01", "quote_processed", None, "pending_specialist"),
        ("S01", "approve", "pending_specialist", "pending_approver"),
        ("U01", "approve", "pending_approver", "approved"),
    ]
    assert all(a["occurred_at"] for a in audit)


def test_rejection_is_recorded_with_a_reason(client):
    client.post("/quotes/DQ-24105/reject", headers=h("S01"), params={"reason": "wrong part"})
    audit = client.get("/quotes/DQ-24105", headers=h("S01")).json()["audit"]
    assert audit[-1]["status_after"] == "rejected"
    assert audit[-1]["details"]["reason"] == "wrong part"
