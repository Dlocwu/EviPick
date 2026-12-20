from __future__ import annotations

import argparse
import asyncio
import json
from typing import Optional

from ..core.agent import build_runtime_agent
from ..runtime.logging_setup import configure_logging
from ..runtime.dotenv_loader import load_dotenv


async def _run_once(
    message: str,
    show_trace: bool,
    use_llm: bool,
    use_mock: bool,
    commerce_source: Optional[str] = None,
    verbose: bool = False,
) -> None:
    configure_logging(verbose)
    agent = build_runtime_agent(
        use_llm=use_llm,
        use_mock=use_mock,
        commerce_source=commerce_source,
    )
    response = await agent.run(message)
    print(response.answer)
    if show_trace:
        print("\n--- trace ---")
        print(json.dumps(response.trace, ensure_ascii=False, indent=2))


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="EviPick 选品决策 Agent (P0 demo)")
    parser.add_argument("message", nargs="+", help="自然语言购物需求")
    parser.add_argument("--trace", action="store_true", help="显示执行轨迹")
    llm_group = parser.add_mutually_exclusive_group()
    llm_group.add_argument("--llm", dest="use_llm", action="store_true", help="启用 LLM（默认行为，保留该参数用于兼容）")
    llm_group.add_argument("--no-llm", dest="use_llm", action="store_false", help="关闭 LLM，仅用规则降级")
    parser.set_defaults(use_llm=True)
    parser.add_argument(
        "--mock",
        action="store_true",
        help="使用本地 Mock 商品数据，忽略已配置的商品源",
    )
    parser.add_argument("--source", dest="commerce_source", choices=["ebay", "mock"], help="覆盖 EVIPICK_COMMERCE_SOURCE")
    parser.add_argument("-v", "--verbose", action="store_true", help="实时打印脱敏调用日志")
    args = parser.parse_args()
    use_llm = args.use_llm
    asyncio.run(_run_once(" ".join(args.message), args.trace, use_llm, args.mock, args.commerce_source, args.verbose))


if __name__ == "__main__":
    main()
