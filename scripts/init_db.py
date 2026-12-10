"""CLI script to initialize SQLite WAL schema and idempotently load synthetic seed data."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ecom_agent.config import AppSettings
from ecom_agent.db import EcomRepository, create_sqlite_engine, seed_database


def main() -> int:
    settings = AppSettings()
    parser = argparse.ArgumentParser(description="Initialize SQLite WAL database and seed data.")
    parser.add_argument(
        "--database-url",
        default=settings.database_url,
        help="Target SQLAlchemy database URL.",
    )
    parser.add_argument(
        "--seed-file",
        type=Path,
        default=settings.seed_catalog_orders_path,
        help="Path to synthetic catalog & orders JSON.",
    )
    args = parser.parse_args()

    if args.database_url.startswith("sqlite:///"):
        db_path = Path(args.database_url.removeprefix("sqlite:///"))
        db_path.parent.mkdir(parents=True, exist_ok=True)

    engine = create_sqlite_engine(args.database_url)
    repo = EcomRepository(engine)
    summary = seed_database(repo, args.seed_file)
    ready = repo.check_ready()
    print(
        json.dumps(
            {
                "wal_mode": ready["wal_mode"],
                "skus_inserted": summary.skus_inserted,
                "orders_inserted": summary.orders_inserted,
                "conversations_inserted": summary.conversations_inserted,
                "tickets_inserted": summary.tickets_inserted,
                "total_skus": summary.total_skus,
                "total_sku_categories": summary.total_sku_categories,
                "total_orders": summary.total_orders,
                "total_order_statuses": summary.total_order_statuses,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
