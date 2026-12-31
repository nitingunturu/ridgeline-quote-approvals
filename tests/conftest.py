import json
from pathlib import Path

import pytest

from ridgeline.config import REPO_ROOT, Settings, load_rules
from ridgeline.pipeline import QuotePipeline, load_drafts
from ridgeline.stock import FixtureStockClient

PROCESSING_NOW = "2026-10-12T09:30:00-05:00"


@pytest.fixture
def settings(tmp_path) -> Settings:
    from datetime import datetime
    return Settings(
        stock_api_url="http://unused",
        reporting_db_path=REPO_ROOT / "data" / "reporting_db",
        drafts_path=REPO_ROOT / "data" / "draft_quotes.json",
        rules_path=REPO_ROOT / "rules.yaml",
        store_path=tmp_path / "test.sqlite3",
        now=datetime.fromisoformat(PROCESSING_NOW),
    )


@pytest.fixture
def rules() -> dict:
    return load_rules(REPO_ROOT / "rules.yaml")


@pytest.fixture
def stock_client() -> FixtureStockClient:
    fixture = json.loads((REPO_ROOT / "data" / "stock_fixture.json").read_text())
    return FixtureStockClient(fixture)


@pytest.fixture
def drafts() -> list[dict]:
    return load_drafts(REPO_ROOT / "data" / "draft_quotes.json")


@pytest.fixture
def results(settings, stock_client, rules, drafts):
    return {q.draft_id: q for q in QuotePipeline(settings, stock_client, rules).process(drafts)}
