"""Runtime settings and the approval rule set.

Rules live in rules.yaml so sales operations can change thresholds without a
code release. Nothing in this module hard-codes a policy value.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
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


class RulesError(ValueError):
    """rules.yaml is malformed in a way that would change routing silently."""


BASELINES = ("list", "contract")
TIER_KEYS = {"name", "when", "approver_role", "scope"}
WHEN_KEYS = ("max_effective_discount_pct", "max_net_total")
SCOPES = ("region", "global")


def validate_rules(rules: Any) -> dict[str, Any]:
    """Refuse a rule set that routing would otherwise misread without error.

    rules.yaml is edited by sales operations. select_tier ignores keys it does
    not know and takes the first tier that matches, so a typo or a reordered
    tier would quietly change who approves what. Every problem found is
    reported at once so one edit can fix them all.
    """
    if not isinstance(rules, dict):
        raise RulesError("rules.yaml must be a mapping")
    problems: list[str] = []

    baseline = (rules.get("pricing") or {}).get("discount_baseline")
    if baseline not in BASELINES:
        problems.append(
            f"pricing.discount_baseline is {baseline!r}; expected one of {', '.join(BASELINES)}"
        )

    hops = (rules.get("approvals") or {}).get("max_backup_hops")
    if isinstance(hops, bool) or not isinstance(hops, int) or hops < 0:
        problems.append(f"approvals.max_backup_hops is {hops!r}; expected a whole number >= 0")

    tiers = rules.get("tiers")
    if not isinstance(tiers, list) or not tiers:
        problems.append("tiers must be a non-empty list")
        raise RulesError("; ".join(problems))

    names: set[str] = set()
    # Each threshold may only loosen from one tier to the next, and once a
    # tier leaves it unbounded every later tier must too. Otherwise a later
    # tier could never match, which is what reordering the tiers produces.
    previous: dict[str, Decimal | None] = {}
    for i, tier in enumerate(tiers):
        label = f"tiers[{i}]"
        if not isinstance(tier, dict):
            problems.append(f"{label} must be a mapping")
            continue
        name = tier.get("name")
        if not isinstance(name, str) or not name:
            problems.append(f"{label} has no name")
        else:
            label = f"tier {name!r}"
            if name in names:
                problems.append(f"{label} is defined twice")
            names.add(name)

        for key in sorted(set(tier) - TIER_KEYS):
            problems.append(f"{label} has unknown key {key!r}")

        when = tier.get("when") or {}
        if not isinstance(when, dict):
            problems.append(f"{label}: 'when' must be a mapping")
            when = {}
        for key in sorted(set(when) - set(WHEN_KEYS)):
            problems.append(
                f"{label} has unknown condition {key!r}; expected {' or '.join(WHEN_KEYS)}"
            )

        for key in WHEN_KEYS:
            raw = when.get(key)
            limit: Decimal | None = None
            if raw is not None:
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    problems.append(f"{label}: {key} is {raw!r}; expected a number")
                    continue
                limit = Decimal(str(raw))
            if key in previous:
                before = previous[key]
                if before is None and limit is not None:
                    problems.append(
                        f"{label} limits {key} after an earlier tier left it unbounded, "
                        "so it can never match; tiers must run least to most senior"
                    )
                elif before is not None and limit is not None and limit < before:
                    problems.append(
                        f"{label}: {key} {limit} is lower than the tier before it ({before}); "
                        "tiers must run least to most senior"
                    )
            previous[key] = limit

        role = tier.get("approver_role")
        scope = tier.get("scope")
        if role is None and scope is not None:
            problems.append(f"{label} has a scope but no approver_role")
        if role is not None:
            if not isinstance(role, str) or not role:
                problems.append(f"{label}: approver_role must be a role name or null")
            if scope not in SCOPES:
                problems.append(
                    f"{label}: scope is {scope!r}; expected {' or '.join(SCOPES)}"
                )

    last = tiers[-1]
    if isinstance(last, dict):
        if last.get("when"):
            problems.append(
                "the last tier must have no conditions, so that every quote matches a tier"
            )
        if last.get("approver_role") is None:
            problems.append(
                "the last tier must name an approver_role; it is where unmatched quotes go"
            )

    if problems:
        raise RulesError("invalid rules.yaml: " + "; ".join(problems))
    return rules


def load_rules(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        return validate_rules(yaml.safe_load(fh))
