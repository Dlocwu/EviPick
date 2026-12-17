import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evipick_agent.env import load_dotenv

load_dotenv()
from evipick_agent.agent import build_runtime_agent


async def main():
    agent = build_runtime_agent(use_llm=True, use_mock=False, jd_source="ebay")
    response = await agent.run(
        "预算700美元，帮我看看 iPhone 17 的口碑怎么样",
        conversation_context={"xhs_consent": True},
    )
    trace = response.trace or {}
    print("=== ANSWER ===")
    print(response.answer[:1500])
    print("=== PLAN ===")
    for step in trace.get("plan", []):
        print("-", step.get("step_id"), step.get("tool"))
    ev = trace.get("evidence", {}) or {}
    results = ev.get("results") or ev
    if isinstance(results, dict):
        for step_id, item in results.items():
            if isinstance(item, dict) and item.get("tool") == "xhs_search_feeds":
                print("=== FEEDBACK STEP", step_id, "notes=", len(item.get("notes", [])))
                for note in item.get("notes", [])[:5]:
                    print("  *", note.get("title"), note.get("url"))
    print("answer_source:", (trace.get("llm") or {}).get("answer_source"))
    print("issues:", [getattr(issue, "code", issue) for issue in (response.issues or [])])
    print("errors:", trace.get("execution_errors"))
    print("xhs_analysis:", trace.get("xhs_analysis"))
    models = trace.get("xhs_models") or []
    for model in models:
        print("MODEL:", model.get("model"), "| analysis_source:", model.get("analysis_source"),
              "| pros:", model.get("pros"), "| cons:", model.get("cons"))


asyncio.run(main())
