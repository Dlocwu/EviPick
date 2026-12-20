from __future__ import annotations

import argparse
import asyncio
import json
import os
from typing import Any, Dict

from ..core.commerce import COMMERCE_SEARCH
from ..runtime.dotenv_loader import load_dotenv
from ..price.monitor import PriceMonitorStore, check_active_monitors
from ..core.agent import build_runtime_agent


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="EviPick 降价监控任务")
    commands = parser.add_subparsers(dest="command", required=True)
    list_parser = commands.add_parser("list", help="列出本地监控任务")
    list_parser.add_argument("--status", choices=["active", "triggered", "cancelled"])
    cancel_parser = commands.add_parser("cancel", help="取消一个监控任务")
    cancel_parser.add_argument("monitor_id")
    commands.add_parser("check", help="立即检查所有启用中的任务")
    watch_parser = commands.add_parser("watch", help="持续按间隔检查启用中的任务")
    watch_parser.add_argument("--interval-minutes", type=float, default=60.0)
    args = parser.parse_args()

    history_db_path = os.environ.get("EVIPICK_PRICE_HISTORY_DB", "").strip()
    if not history_db_path:
        parser.error("EVIPICK_PRICE_HISTORY_DB cannot be empty when monitoring is enabled")
    store = PriceMonitorStore(history_db_path)
    if args.command == "list":
        _print({"monitors": store.list(args.status), "counts": store.counts()})
        return
    if args.command == "cancel":
        cancelled = store.cancel(args.monitor_id)
        _print({"cancelled": cancelled, "monitor_id": args.monitor_id})
        return
    agent = build_runtime_agent()
    search_tool = agent.registry.get(COMMERCE_SEARCH)
    if search_tool is None:
        parser.error("configured commerce source does not provide commerce_search")
    search = search_tool.handler
    if args.command == "check":
        _print(asyncio.run(check_active_monitors(store, search)))
        return
    if args.interval_minutes <= 0:
        parser.error("--interval-minutes must be greater than zero")
    try:
        asyncio.run(_watch(store, search, args.interval_minutes * 60))
    except KeyboardInterrupt:
        pass


async def _watch(
    store: PriceMonitorStore,
    search: Any,
    interval_seconds: float,
) -> None:
    while True:
        _print(await check_active_monitors(store, search))
        await asyncio.sleep(interval_seconds)


def _print(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
