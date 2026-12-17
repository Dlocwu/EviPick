import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evipick_agent.env import load_dotenv

load_dotenv()
from evipick_agent.agent import build_runtime_agent
from evipick_agent.conversation import ConversationManager
from evipick_agent.persona_flow import PersonaFlow
from evipick_agent.persona_metrics import get_default_metrics_store


async def main():
    agent = build_runtime_agent(use_llm=True, use_mock=False, commerce_source="ebay")
    metrics = get_default_metrics_store()
    flow = PersonaFlow(ConversationManager(agent), metrics=metrics)
    r1 = await flow.chat("预算600美元以内买iPhone，拍照好一点")
    sid = r1.session_id
    print("=== TURN 1 ===\n", r1.response.answer[:400])
    for name in ("大米", "极客"):
        r = await flow.chat(name, sid)
        trace = r.response.trace
        p = trace.get("persona", {})
        llm = trace.get("llm", {}) or {}
        rv = llm.get("response_verification") or {}
        print("\n=== 角色: %s ===" % name)
        print(r.response.answer[:600])
        print("-- answer_source=%s pool=%s ranked=%s" % (
            llm.get("answer_source"), p.get("pool_count"),
            [(x.get("rank"), x.get("title")) for x in (p.get("ranked") or [])],
        ))
        print("-- verification=%s hard_gate=%s" % (rv.get("decision"), rv.get("hard_gate_issues")))
    flow.rate_trust(sid, 4.5)
    if metrics is not None:
        print("\n=== METRICS ===\n", metrics.summary())
        metrics.close()


asyncio.run(main())
