import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Coroutine
from dataclasses import asdict
from typing import Any

from app.ingestion.importer import run_import
from app.ingestion.indexing import run_indexing
from app.ingestion.sources import SOURCES
from app.settings import Settings


def _stage[T](name: str, work: Coroutine[Any, Any, T]) -> T | None:
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    try:
        return asyncio.run(work, loop_factory=loop_factory)
    except Exception as exc:
        print(f"{name} failed ({type(exc).__name__}). Rerun to resume safely.", file=sys.stderr)
        return None


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    logging.getLogger("app").setLevel(logging.INFO)
    parser = argparse.ArgumentParser(
        description="Import GT and Atlanta calendar events, then summarize and index them."
    )
    parser.add_argument(
        "--source",
        action="append",
        choices=list(SOURCES),
        help="import one calendar; repeat to select several (default: all calendars)",
    )
    args = parser.parse_args()
    settings = Settings()
    if settings.missing("database_url"):
        parser.error("set EVENTSCOUT_DATABASE_URL in apps/api/.env")
    ai_keys = settings.missing("openai_api_key", "pinecone_api_key")
    if ai_keys:
        print(f"Skipping summaries and indexing: set {', '.join(ai_keys)}.", file=sys.stderr)
    try:
        imported = _stage("Import", run_import(settings, source_names=args.source))
        indexed = None if ai_keys else _stage("Indexing", run_indexing(settings))
    except KeyboardInterrupt:
        print("Interrupted. Rerun the command to resume safely.", file=sys.stderr)
        return 130
    stages = {"import": imported, "index": indexed}
    report = {name: asdict(result) if result else None for name, result in stages.items()}
    print(json.dumps(report, indent=2, ensure_ascii=True))
    failed = imported is None or imported.failed or not indexed or indexed.errors
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
