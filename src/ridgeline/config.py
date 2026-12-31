"""Runtime settings and the approval rule set.

Rules live in rules.yaml so sales operations can change thresholds without a
code release. Nothing in this module hard-codes a policy value.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]

# The policy fixes a processing time so the sample run is reproducible.
DEFAULT_NOW = "2026-10-12T09:30:00-05:00"


@dataclass(frozen=True)
class Settings:
    stock_api_url: str
    reporting_db_path: Path
    drafts_path: Path
    rules_path: Path
    store_path: Path
    now: datetime

    @classmethod
    def from_env(cls) -> "Settings":
        def p(key: str, default: str) -> Path:
            raw = Path(os.environ.get(key, default))
            return raw if raw.is_absolute() else (REPO_ROOT / raw).resolve()

        return cls(
            stock_api_url=os.environ.get("STOCK_API_URL", "http://localhost:8080").rstrip("/"),
            reporting_db_path=p("REPORTING_DB_PATH", "data/reporting_db"),
            drafts_path=p("DRAFTS_PATH", "data/draft_quotes.json"),
            rules_path=p("RULES_PATH", "rules.yaml"),
            store_path=p("STORE_PATH", "ridgeline.sqlite3"),
            now=datetime.fromisoformat(os.environ.get("PROCESSING_NOW", DEFAULT_NOW)),
        )


def load_rules(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)
