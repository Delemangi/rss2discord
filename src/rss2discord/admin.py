"""Read-only local inspection and dry-run scraping."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path

import yaml
from pydantic import ValidationError

from rss2discord.configuration import FeedConfig, load_config
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError, safe_error_cause
from rss2discord.health_report import build_health_summary, format_health_summary
from rss2discord.providers.pazar3.pacing import Pazar3RequestPacer
from rss2discord.providers.registry import build_discovery_strategy
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.base import ScraperStrategy


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rss2discord-admin")
    parser.add_argument(
        "--database",
        type=Path,
        default=Path(os.environ.get("STATE_DB_PATH", "data/state.db")),
        help="local SQLite state database (defaults to STATE_DB_PATH)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ.get("CONFIG_PATH", "config/config.yaml")),
        help="configuration file (defaults to CONFIG_PATH)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    health = commands.add_parser("health")
    health.add_argument("health_command", nargs="?", choices=("list",), default="list")
    health.add_argument("--feed-id")

    summary = commands.add_parser("summary")
    summary.add_argument("--json", action="store_true")

    notifications = commands.add_parser("notifications")
    notifications.add_argument(
        "notification_command",
        nargs="?",
        choices=("list",),
        default="list",
    )
    notifications.add_argument("--feed-id")
    notifications.add_argument(
        "--status",
        choices=("pending", "sent", "dead_lettered"),
    )
    notifications.add_argument("--limit", type=int, default=100)

    scrape = commands.add_parser(
        "scrape",
        help="fetch one feed and print raw strategy entries without delivering them",
    )
    scrape.add_argument("--feed", required=True, help="configured feed ID")
    scrape.add_argument("--limit", type=int, default=20)
    scrape.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "scrape":
        return _scrape(args)
    try:
        with DeliveryStore(args.database, read_only=True) as store:
            if args.command == "health":
                _print_json(
                    [asdict(record) for record in store.list_health(args.feed_id)],
                )
                return 0
            if args.command == "summary":
                report = build_health_summary(store, args.database)
                if args.json:
                    _print_json(asdict(report))
                else:
                    print(format_health_summary(report))
                return 0
            if args.command == "notifications":
                _print_json(
                    list(
                        store.list_price_notifications(
                            args.feed_id,
                            args.status,
                            args.limit,
                        ),
                    ),
                )
                return 0
    except (ValueError, OSError, sqlite3.Error) as error:
        return _error(str(error))
    return 2


def _scrape(args: argparse.Namespace) -> int:
    if args.limit < 1:
        return _error("--limit must be positive")
    try:
        config = load_config(args.config)
    except FileNotFoundError:
        return _error(f"Configuration file not found: {args.config}")
    except (yaml.YAMLError, ValidationError, ValueError, OSError):
        return _error("Invalid configuration")
    feed = next((item for item in config.feeds if item.id == args.feed), None)
    if feed is None:
        return _error(f"Feed not found: {args.feed}")

    try:
        strategy = build_discovery_strategy(
            feed.strategy,
            is_shutdown_requested=lambda: False,
            sleep=_blocking_sleep,
            pazar3_pacer=Pazar3RequestPacer(time.monotonic),
        )
    except Exception as error:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        return _error(f"Unable to build discovery strategy ({type(error).__name__})")

    if strategy is None:
        return _error(
            f"Feed {feed.id} uses {feed.strategy!r}, which has no discovery scraper",
        )

    retries: list[dict[str, object]] = []

    def on_retry(error: FeedFetchError, delay: float) -> None:
        retries.append(
            {
                "cause": safe_error_cause(error),
                "delay_seconds": round(delay, 2),
            },
        )

    started_at = time.monotonic()
    try:
        entries, source_title = FetchRetryPolicy(
            sleep=_blocking_sleep,
            on_retry=on_retry,
        ).execute(lambda: strategy.fetch_entries(feed.url))
    except Exception as error:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        return _error(f"Scrape failed ({safe_error_cause(error)})")
    duration_ms = max(0, int((time.monotonic() - started_at) * 1000))

    store = _open_read_only_store(args.database)
    try:
        initialized, records = _delivery_report(
            store,
            strategy,
            feed,
            entries[: args.limit],
        )
    finally:
        if store is not None:
            store.close()

    report: dict[str, object] = {
        "feed": feed.id,
        "strategy": feed.strategy,
        "url": feed.url,
        "source_title": source_title,
        "duration_ms": duration_ms,
        "entries_total": len(entries),
        "entries_shown": len(records),
        "initialized": initialized,
        "seed_existing_on_first_fetch": bool(
            feed.seed_existing_on_first_fetch or strategy.seed_existing_on_first_fetch,
        ),
        "fetch_retries": retries,
        "entries": records,
    }
    if args.json:
        _print_json(report)
    else:
        _print_scrape_report(report)
    return 0


def _open_read_only_store(database_path: Path) -> DeliveryStore | None:
    if not database_path.exists():
        return None
    try:
        return DeliveryStore(database_path, read_only=True)
    except sqlite3.Error:
        return None


def _delivery_report(
    store: DeliveryStore | None,
    strategy: ScraperStrategy,
    feed: FeedConfig,
    entries: list[object],
) -> tuple[bool | None, list[dict[str, object]]]:
    if store is None:
        return None, [_entry_report(strategy, feed, entry, None) for entry in entries]
    try:
        initialized = store.is_feed_initialized(feed.id)
        records = [_entry_report(strategy, feed, entry, store) for entry in entries]
    except sqlite3.Error:
        return None, [_entry_report(strategy, feed, entry, None) for entry in entries]
    return initialized, records


def _entry_report(
    strategy: ScraperStrategy,
    feed: FeedConfig,
    entry: object,
    store: DeliveryStore | None,
) -> dict[str, object]:
    entry_id: object = None
    try:
        entry_id = strategy.get_entry_id(entry)
        data = strategy.get_entry_data(entry)
    except Exception as error:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        return {
            "id": None if entry_id is None else str(entry_id),
            "delivered": None,
            "error": safe_error_cause(error),
            "title": None,
            "link": None,
            "timestamp": None,
            "categories": [],
            "image_url": None,
            "source_metrics": [],
        }
    return {
        "id": None if entry_id is None else str(entry_id),
        "delivered": (
            store.has_delivered(feed.id, str(entry_id))
            if store is not None and entry_id is not None
            else None
        ),
        "title": data.title,
        "link": data.link,
        "timestamp": data.timestamp,
        "categories": list(data.categories),
        "image_url": data.image_url,
        "source_metrics": [
            {"label": metric.label, "value": metric.value}
            for metric in data.source_metrics
        ],
    }


def _print_scrape_report(report: dict[str, object]) -> None:
    print(f"Feed: {report['feed']} ({report['strategy']})")
    print(f"URL: {report['url']}")
    print(f"Source title: {report['source_title']}")
    print(
        f"Entries: {report['entries_total']} total, showing {report['entries_shown']}",
    )
    print(f"Duration: {report['duration_ms']} ms")
    print(f"Initialized: {report['initialized']}")
    print(f"Seed existing on first fetch: {report['seed_existing_on_first_fetch']}")
    retries = report["fetch_retries"]
    print(f"Fetch retries: {len(retries) if isinstance(retries, list) else 0}")
    entries = report["entries"]
    if not isinstance(entries, list) or not entries:
        print("No entries parsed.")
        return
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            continue
        error = entry.get("error")
        if error:
            print(f"{index}. {entry.get('id') or '<unknown>'} error={error}")
            continue
        delivered = entry.get("delivered")
        delivered_text = "unknown" if delivered is None else str(delivered).lower()
        print(
            f"{index}. {entry.get('id')} delivered={delivered_text} "
            f"| {entry.get('title')}",
        )
        print(f"   {entry.get('link')}")
        if entry.get("timestamp"):
            print(f"   timestamp={entry['timestamp']}")
        categories = entry.get("categories")
        if isinstance(categories, list) and categories:
            print(f"   categories={', '.join(str(item) for item in categories)}")
        metrics = entry.get("source_metrics")
        if isinstance(metrics, list) and metrics:
            rendered = ", ".join(
                f"{metric['label']}={metric['value']}"
                for metric in metrics
                if isinstance(metric, dict)
            )
            if rendered:
                print(f"   {rendered}")


def _blocking_sleep(seconds: float) -> bool:
    time.sleep(seconds)
    return True


def _print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=True, sort_keys=True, default=str))


def _error(message: str) -> int:
    print(message)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
