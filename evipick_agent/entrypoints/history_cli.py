from __future__ import annotations

import argparse
import json
import os
from decimal import (
    Decimal,
    InvalidOperation,
    ROUND_HALF_UP,
)
from pathlib import Path
from typing import Any, Dict

from ..runtime.dotenv_loader import load_dotenv
from ..price.history import PriceHistoryStore


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="EviPick 本地价格历史管理")
    parser.add_argument(
        "--database",
        default=os.environ.get("EVIPICK_PRICE_HISTORY_DB", _default_db()),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show", help="输出商品的日级价格历史")
    show.add_argument("sku_id")
    show.add_argument("--days", type=int, default=180)
    importer = commands.add_parser("import", help="导入已获授权的外部历史价格 JSON")
    importer.add_argument("file")
    importer.add_argument("--source", required=True)
    args = parser.parse_args()

    store = PriceHistoryStore(args.database)
    if args.command == "show":
        _print(store.history(args.sku_id, args.days))
        return
    payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        parser.error("import file must contain a JSON object")
    sku_id = str(payload.get("sku_id") or "").strip()
    raw_points = payload.get("points")
    if not isinstance(raw_points, list):
        parser.error("import file must contain a points array")
    points = [_normalize_point(point) for point in raw_points]
    imported = store.record_history_points(
        sku_id,
        points,
        source=args.source,
        title=str(payload.get("title") or ""),
    )
    _print({"sku_id": sku_id, "source": args.source, "imported": imported})


def _normalize_point(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("each point must be an object")
    price_cents = value.get("price_cents")
    if price_cents is None and value.get("price_yuan") is not None:
        try:
            price_cents = int(
                (Decimal(str(value["price_yuan"])) * 100).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("invalid price_yuan") from exc
    if not isinstance(price_cents, int):
        raise ValueError("each point requires price_cents or price_yuan")
    return {
        "date": value.get("date"),
        "observed_at": value.get("observed_at"),
        "price_cents": price_cents,
    }


def _default_db() -> str:
    return str(Path(__file__).resolve().parents[2] / ".evipick" / "price_history.sqlite3")


def _print(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
