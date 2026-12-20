import unittest
from datetime import date

from evipick_agent.core.agent import EviPickAgent
from evipick_agent.entrypoints.chat import run_repl
from evipick_agent.core.conversation import ConversationManager
from evipick_agent.tools import build_mock_registry
from evipick_agent.tools import register_zhihu_tools
from evipick_agent.tools.zhihu import ZhihuError


class ChatReplTests(unittest.IsolatedAsyncioTestCase):
    async def test_zhihu_consent_then_resumes_search(self):
        class FakeZhihu:
            async def search_feeds(self, keyword, max_notes=12, _idempotency_key=""):
                return {
                    "items": [
                        {
                            "note_id": "n1",
                            "title": "游戏本推荐",
                            "text": "联想拯救者 Y9000P 游戏本推荐",
                            "url": "https://www.zhihu.com/question/n1",
                            "captured_at": "2026-09-19T00:00:00+00:00",
                        }
                    ]
                }

        registry = build_mock_registry()
        register_zhihu_tools(registry, FakeZhihu())
        manager = ConversationManager(EviPickAgent(registry))
        messages = iter(
            ["预算10000元，请去知乎搜索游戏本", "允许", "/quit"]
        )
        output = []
        await run_repl(
            manager,
            input_fn=lambda prompt: next(messages),
            output_fn=output.append,
        )

        rendered = "\n".join(output)
        self.assertIn("联想拯救者 Y9000P", rendered)
        self.assertNotIn("[校验未通过]", rendered)

    async def test_zhihu_not_logged_in_explains_cookie_setup(self):
        class LoggedOutZhihu:
            async def search_feeds(self, keyword, max_notes=12, _idempotency_key=""):
                raise ZhihuError(
                    "ZHIHU_NOT_LOGGED_IN: 未登录",
                    code="ZHIHU_NOT_LOGGED_IN",
                )

        registry = build_mock_registry()
        register_zhihu_tools(registry, LoggedOutZhihu())
        manager = ConversationManager(EviPickAgent(registry))
        messages = iter(
            ["预算10000元，请去知乎搜索游戏本", "允许", "/quit"]
        )
        output = []
        await run_repl(
            manager,
            input_fn=lambda prompt: next(messages),
            output_fn=output.append,
        )

        rendered = "\n".join(output)
        self.assertIn("EVIPICK_ZHIHU_COOKIE", rendered)
        self.assertIn("没有生成无来源的型号推荐", rendered)

    async def test_multi_turn_and_commands(self):
        messages = iter(
            [
                "预算1000，推荐降噪蓝牙耳机",
                "那现在能买吗？",
                "/history",
                "/session",
                "/new",
                "/quit",
            ]
        )
        output = []
        manager = ConversationManager(
            EviPickAgent(build_mock_registry(today=date(2026, 9, 15)))
        )
        await run_repl(
            manager,
            input_fn=lambda prompt: next(messages),
            output_fn=output.append,
        )
        rendered = "\n".join(output)
        self.assertIn("数据源：自定义", rendered)
        self.assertIn("漫步者", rendered)
        self.assertIn("时机建议", rendered)
        self.assertIn("当前会话：", rendered)
        self.assertIn("已开始新会话", rendered)

    async def test_trace_toggle(self):
        messages = iter(["/trace on", "推荐机械键盘", "/trace off", "/quit"])
        output = []
        manager = ConversationManager(EviPickAgent(build_mock_registry()))
        await run_repl(manager, input_fn=lambda prompt: next(messages), output_fn=output.append)
        rendered = "\n".join(output)
        self.assertIn("执行轨迹已开启", rendered)
        self.assertIn("[trace]", rendered)
        self.assertIn("执行轨迹已关闭", rendered)

    async def test_log_toggle(self):
        messages = iter(["/log on", "/log off", "/quit"])
        output = []
        manager = ConversationManager(EviPickAgent(build_mock_registry()))
        await run_repl(manager, input_fn=lambda prompt: next(messages), output_fn=output.append)
        rendered = "\n".join(output)
        self.assertIn("调用日志已开启", rendered)
        self.assertIn("调用日志已关闭", rendered)


if __name__ == "__main__":
    unittest.main()
