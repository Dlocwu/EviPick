import asyncio
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evipick_agent.tools.zol import ZolTools


async def main():
    tools = ZolTools()
    for keyword in ("iPhone 17", "MacBook Air M4", "华为 Mate 70"):
        try:
            notes = tools._zol_review_notes(keyword, 5)
            print("=== %s zol_reviews total=%s" % (keyword, len(notes)))
            for item in notes[:3]:
                print("-", item["title"][:50], "|", item["text"][:120], "|", item["url"][:90])
        except Exception as exc:  # noqa: BLE001
            print("=== %s zol ERROR %s: %s" % (keyword, type(exc).__name__, str(exc)[:200]))
            traceback.print_exc()
        try:
            notes = tools._bing_web_notes(keyword, 5)
            print("=== %s bing total=%s" % (keyword, len(notes)))
            for item in notes[:2]:
                print("-", item["title"][:50], "|", item["text"][:120], "|", item["url"][:90])
        except Exception as exc:  # noqa: BLE001
            print("=== %s bing ERROR %s: %s" % (keyword, type(exc).__name__, str(exc)[:200]))


asyncio.run(main())
