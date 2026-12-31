"""Process the sample drafts and write outputs/routing_results.json."""
from __future__ import annotations

import argparse
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from .config import REPO_ROOT, Settings, load_rules
from .pipeline import QuotePipeline, load_drafts
from .stock import FixtureStockClient, StockClient
from .store import Store


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ridgeline")
    ap.add_argument("--offline", action="store_true",
                    help="read stock from the fixture instead of the API")
    ap.add_argument("--out", default="outputs/routing_results.json")
    ap.add_argument("--baseline", choices=["list", "contract"],
                    help="override pricing.discount_baseline for this run")
    ap.add_argument("--no-store", action="store_true", help="skip writing to the local store")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(levelname)-7s %(name)s: %(message)s",
    )

    settings = Settings.from_env()
    rules = load_rules(settings.rules_path)
    if args.baseline:
        rules["pricing"]["discount_baseline"] = args.baseline

    if args.offline:
        fixture = json.loads(
            (settings.drafts_path.parent / "stock_fixture.json").read_text(encoding="utf-8")
        )
        client: StockClient = FixtureStockClient(fixture)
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
    drafts = load_drafts(settings.drafts_path)
    results = pipeline.process(drafts)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = REPO_ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps([q.to_output() for q in results], indent=2) + "\n", encoding="utf-8"
    )

    if not args.no_store:
        store = Store(settings.store_path)
        for q in results:
            store.upsert_quote(q, datetime.now(timezone.utc), actor_id="system")

    print(f"processing time   {settings.now.isoformat()}")
    print(f"discount baseline {rules['pricing']['discount_baseline']}")
    print(f"export age        {pipeline.snapshot.export_age_hours:.1f}h "
          f"(limit {rules['specialist_review']['max_reporting_export_age_hours']}h)")
    print("-" * 94)
    print(f"{'draft':<10}{'status':<20}{'net_total':>12}{'eff %':>8}  {'approver':<9}flags")
    print("-" * 94)
    for q in results:
        print(f"{q.draft_id:<10}{q.status:<20}{float(q.net_total):>12,.2f}"
              f"{float(q.effective_discount_pct):>8.2f}  {str(q.approver_id or '-'):<9}"
              f"{len(q.specialist_review_flags)}")
        for f in q.specialist_review_flags:
            print(f"{'':<10}  line {str(f['line'] or '-'):<4} {f['reason']}")
        if q.duplicate_of:
            print(f"{'':<10}  duplicate_of {q.duplicate_of}")
    print("-" * 94)
    print(f"wrote {out_path.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
