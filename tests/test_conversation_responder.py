import unittest

from evipick_agent.llm.conversation_responder import LLMConversationResponder


class CapturingProvider:
    provider_name = "deepseek"
    model = "conversation-history-test"

    def __init__(self):
        self.messages = []

    async def complete_json(self, messages, schema, max_tokens=0, temperature=None):
        self.messages = messages
        return {"reply": "我记得我们刚才聊过电脑。"}


class ConversationResponderTests(unittest.IsolatedAsyncioTestCase):
    async def test_recent_history_is_sent_before_current_message(self):
        provider = CapturingProvider()
        result = await LLMConversationResponder(provider).respond(
            "你还记得吗？",
            history=[
                {"user": "我想买电脑", "assistant": "主要做什么用？"},
            ],
        )

        self.assertIn("电脑", result.text)
        roles = [message.role for message in provider.messages]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertEqual(provider.messages[-1].content, "你还记得吗？")


if __name__ == "__main__":
    unittest.main()
