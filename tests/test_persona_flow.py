import asyncio
import unittest
from types import SimpleNamespace

from evipick_agent.conversation import ConversationManager
from evipick_agent.models import AgentResponse, Intent
from evipick_agent.persona_flow import PersonaFlow


class FakeRouter:
    def route(self, message):
        return SimpleNamespace(intent=Intent.PRODUCT_RECOMMEND)


class FakeAgent:
    data_source = "mock_ebay"

    def __init__(self, answer_source=None):
        self.router = FakeRouter()
        self.calls = []
        self.contexts = []
        self.answer_source = answer_source

    async def run(self, message, conversation_context=None):
        self.calls.append(message)
        self.contexts.append(conversation_context or {})
        recs = [
            {
                "rank": 1, "sku_id": "a", "title": "iPhone 15 256GB",
                "current_price_cents": 79999, "currency": "USD", "condition": "New",
                "brand": "Apple", "color": "Black",
                "aspects": {"Model": "iPhone 15", "Storage Capacity": "256GB"},
            },
            {
                "rank": 2, "sku_id": "b", "title": "iPhone 14 128GB",
                "current_price_cents": 52999, "currency": "USD", "condition": "New",
                "brand": "Apple", "color": "Midnight",
                "aspects": {"Model": "iPhone 14", "Storage Capacity": "128GB"},
            },
            {
                "rank": 3, "sku_id": "c", "title": "iPhone 13 128GB",
                "current_price_cents": 49999, "currency": "USD", "condition": "New",
                "brand": "Apple", "color": "Midnight",
                "aspects": {"Model": "iPhone 13", "Storage Capacity": "128GB"},
            },
        ]
        trace = {"recommendations": recs, "goal": {"category": "手机"}}
        if self.answer_source:
            trace["llm"] = {"answer_source": self.answer_source}
        return AgentResponse(
            run_id="r1",
            intent=Intent.PRODUCT_RECOMMEND,
            answer="原回答",
            verified=True,
            issues=[],
            trace=trace,
        )


def _make_flow():
    agent = FakeAgent()
    manager = ConversationManager(agent)
    return PersonaFlow(manager), agent


class PersonaFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_request_presents_five_personas_without_agent_call(self):
        flow, agent = _make_flow()
        result = await flow.chat("预算4000买手机，拍照好一点")
        self.assertEqual(agent.calls, [])
        self.assertEqual(result.response.trace["workflow_stage"], "awaiting_persona_selection")
        self.assertIn("5 位带货博主", result.response.answer)
        self.assertIn("大米", result.response.answer)

    async def test_select_persona_ranks_recommendations(self):
        flow, agent = _make_flow()
        first = await flow.chat("预算4000买手机，拍照好一点")
        session_id = first.session_id
        selected = await flow.chat("1", session_id)
        self.assertEqual(agent.calls, ["预算4000买手机，拍照好一点"])
        persona = selected.response.trace["persona"]
        self.assertTrue(persona["persona_id"])
        recs = selected.response.trace["recommendations"]
        self.assertGreaterEqual(len(recs), 1)
        self.assertLessEqual(len(recs), 3)
        self.assertEqual([rec["rank"] for rec in recs], list(range(1, len(recs) + 1)))
        self.assertIn("persona_score", recs[0])
        self.assertIn("按自己的偏好", selected.response.answer)
        self.assertIn(persona["name"], selected.response.answer)

    async def test_cold_start_questions_then_tag_answers(self):
        flow, agent = _make_flow()
        first = await flow.chat("帮我看看买什么")
        self.assertEqual(first.response.trace["workflow_stage"], "awaiting_persona_cold_start")
        self.assertIn("两个小问题", first.response.answer)
        second = await flow.chat("划算，3-5千", first.session_id)
        self.assertEqual(second.response.trace["workflow_stage"], "awaiting_persona_selection")
        self.assertIn("5 位带货博主", second.response.answer)
        self.assertEqual(agent.calls, [])

    async def test_auto_pick_selects_first_candidate(self):
        flow, agent = _make_flow()
        first = await flow.chat("拍照好一点")
        picked = await flow.chat("你帮我选", first.session_id)
        self.assertEqual(len(agent.calls), 1)
        self.assertIn("persona", picked.response.trace)
        self.assertTrue(picked.response.trace["persona"]["persona_id"])

    async def test_selected_persona_persists_across_turns(self):
        flow, agent = _make_flow()
        first = await flow.chat("预算4000买手机，拍照好一点")
        await flow.chat("大米", first.session_id)
        follow_up = await flow.chat("再帮我看看其他款", first.session_id)
        self.assertEqual(len(agent.calls), 2)
        self.assertEqual(follow_up.response.trace["persona"]["persona_id"], "dami")

    async def test_unrecognized_reply_represents_cards(self):
        flow, agent = _make_flow()
        first = await flow.chat("预算4000买手机，拍照好一点")
        again = await flow.chat("算了买耳机吧", first.session_id)
        self.assertEqual(agent.calls, [])
        self.assertEqual(again.response.trace["workflow_stage"], "awaiting_persona_selection")
        self.assertIn("5 位带货博主", again.response.answer)

    async def test_persona_context_passed_to_agent(self):
        flow, agent = _make_flow()
        first = await flow.chat("预算4000买手机，拍照好一点")
        await flow.chat("大米", first.session_id)
        persona_context = agent.contexts[0].get("persona")
        self.assertEqual(persona_context["persona_id"], "dami")
        self.assertEqual(persona_context["name"], "大米")
        self.assertIn("imaging", persona_context["weights"])

    async def test_switch_persona_by_name_reuses_last_need(self):
        flow, agent = _make_flow()
        first = await flow.chat("预算4000买手机，拍照好一点")
        await flow.chat("大米", first.session_id)
        switched = await flow.chat("极客", first.session_id)
        self.assertEqual(len(agent.calls), 2)
        self.assertEqual(agent.calls[1], "预算4000买手机，拍照好一点")
        self.assertEqual(switched.response.trace["persona"]["persona_id"], "jike")
        self.assertIn("极客", switched.response.answer)
        self.assertEqual(agent.contexts[1]["persona"]["persona_id"], "jike")

    async def test_switch_persona_phrase_presents_cards(self):
        flow, agent = _make_flow()
        first = await flow.chat("预算4000买手机，拍照好一点")
        await flow.chat("大米", first.session_id)
        presented = await flow.chat("换个博主", first.session_id)
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(presented.response.trace["workflow_stage"], "awaiting_persona_selection")
        self.assertIn("5 位带货博主", presented.response.answer)

    async def test_llm_persona_answer_is_kept(self):
        agent = FakeAgent(answer_source="llm")
        flow = PersonaFlow(ConversationManager(agent))
        first = await flow.chat("预算4000买手机，拍照好一点")
        picked = await flow.chat("大米", first.session_id)
        # LLM 已按角色口吻生成回答时，不被确定性摘要覆盖
        self.assertEqual(picked.response.answer, "原回答")
        self.assertEqual(picked.response.trace["persona"]["persona_id"], "dami")


class FakeSessionRepository:
    def __init__(self):
        self.records = {}

    def initialize(self):
        return None

    def load(self, session_id):
        record = self.records.get(session_id)
        return dict(record) if record else None

    def save(self, record):
        self.records[record["session_id"]] = record

    def delete(self, session_id):
        return self.records.pop(session_id, None) is not None


class PersonaPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_persona_selection_survives_restart(self):
        repository = FakeSessionRepository()
        agent = FakeAgent()
        flow = PersonaFlow(ConversationManager(agent, repository=repository))
        first = await flow.chat("预算4000买手机，拍照好一点")
        session_id = first.session_id
        self.assertTrue(repository.records[session_id]["context"]["persona"]["awaiting_selection"])

        # 模拟进程重启：新 manager / 新 flow，缓存为空，从仓库恢复会话
        restarted_agent = FakeAgent()
        restarted = PersonaFlow(
            ConversationManager(restarted_agent, repository=repository)
        )
        picked = await restarted.chat("大米", session_id)
        self.assertEqual(len(restarted_agent.calls), 1)
        self.assertEqual(picked.response.trace["persona"]["persona_id"], "dami")
        self.assertEqual(
            repository.records[session_id]["context"]["persona"]["active_persona_id"],
            "dami",
        )

    async def test_active_persona_and_profile_survive_restart(self):
        repository = FakeSessionRepository()
        flow = PersonaFlow(ConversationManager(FakeAgent(), repository=repository))
        first = await flow.chat("预算4000买手机，拍照好一点")
        await flow.chat("大米", first.session_id)

        restarted_agent = FakeAgent()
        restarted = PersonaFlow(
            ConversationManager(restarted_agent, repository=repository)
        )
        follow_up = await restarted.chat("再帮我看看其他款", first.session_id)
        self.assertEqual(follow_up.response.trace["persona"]["persona_id"], "dami")
        persona_context = restarted_agent.contexts[0].get("persona")
        self.assertEqual(persona_context["persona_id"], "dami")
        saved_profile = repository.records[first.session_id]["context"]["persona"]["profile"]
        self.assertIn("imaging", saved_profile["tendency"])


if __name__ == "__main__":
    unittest.main()
