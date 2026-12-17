from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List

from .commerce import COMMERCE_SEARCH
from .env import load_dotenv
from .observability import safe_error
from .tools import build_ebay_registry
from .tools.jd_ant_planet import AntPlanetJDConfig, AntPlanetJDTools
from .tools.xhs_mcp import XHSMCPTools


Probe = Callable[[], Awaitable[Dict[str, Any]]]


async def _probe_ebay(keyword: str) -> Dict[str, Any]:
    tool = build_ebay_registry().get(COMMERCE_SEARCH)
    assert tool is not None
    result = await tool.handler(keyword=keyword, page_size=3)
    items = result.get("items", [])
    return {
        "status": "ok" if items else "degraded",
        "source": result.get("source"),
        "currency": result.get("currency"),
        "result_count": len(items),
    }


async def _probe_xhs() -> Dict[str, Any]:
    logged_in = await XHSMCPTools().check_login_status()
    return {
        "status": "ok" if logged_in else "action_required",
        "logged_in": logged_in,
    }


async def _probe_jd(keyword: str) -> Dict[str, Any]:
    tools = AntPlanetJDTools(AntPlanetJDConfig.from_env())
    result = await tools.search(keyword=keyword, page_size=3)
    items = result.get("items", [])
    return {
        "status": "ok" if items else "degraded",
        "source": result.get("source"),
        "result_count": len(items),
        "experimental": True,
    }


async def run_smoke_checks(
    sources: List[str],
    keyword: str,
) -> Dict[str, Any]:
    probes: Dict[str, Probe] = {
        "ebay": lambda: _probe_ebay(keyword),
        "xhs": _probe_xhs,
        "jd": lambda: _probe_jd(keyword),
    }
    results: Dict[str, Any] = {}
    for source in sources:
        started = datetime.now(timezone.utc)
        try:
            result = await probes[source]()
        except Exception as exc:
            result = {
                "status": "error",
                "error_type": type(exc).__name__,
                "error_code": getattr(exc, "code", None),
                "message": safe_error(exc, limit=240),
            }
        result["elapsed_ms"] = int(
            (datetime.now(timezone.utc) - started).total_seconds() * 1000
        )
        results[source] = result
    statuses = [item.get("status") for item in results.values()]
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "keyword": keyword,
        "overall_status": "ok" if statuses and all(value == "ok" for value in statuses) else "degraded",
        "sources": results,
    }


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="EviPick live dependency smoke checks")
    parser.add_argument(
        "--sources",
        default="ebay,xhs",
        help="comma-separated sources: ebay,xhs,jd; JD is experimental",
    )
    parser.add_argument("--keyword", default="iPhone 15", help="safe smoke-test query")
    parser.add_argument("--output", help="optional JSON report path")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero unless every requested source reports ok",
    )
    args = parser.parse_args()
    sources = list(dict.fromkeys(value.strip().lower() for value in args.sources.split(",") if value.strip()))
    unsupported = [source for source in sources if source not in {"ebay", "xhs", "jd"}]
    if unsupported:
        parser.error("unsupported sources: %s" % ", ".join(unsupported))
    report = asyncio.run(run_smoke_checks(sources, args.keyword.strip()))
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        Path(args.output).expanduser().write_text(rendered + "\n", encoding="utf-8")
    if args.strict and report["overall_status"] != "ok":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
