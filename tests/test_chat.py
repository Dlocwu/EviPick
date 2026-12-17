import unittest
from datetime import date
from unittest.mock import patch

from evipick_agent.agent import EviPickAgent
from evipick_agent.chat import run_repl
from evipick_agent.conversation import ConversationManager
from evipick_agent.tools import build_mock_registry
from evipick_agent.tools.jd_ant_planet import AntPlanetJDError
from evipick_agent.tools import register_xhs_tools
from evipick_agent.tools.xhs_mcp import XHSMCPError


def consent_gated_mock_registry():
    registry = build_mock_registry()
    spec = registry.get("commerce_search")
    original = spec.handler

    async def search(allow_browser_fallback=False, **kwargs):
        if not allow_browser_fallback:
            raise AntPlanetJDError(
                "browser consent required",
                code="JD_BROWSER_CONSENT_REQUIRED",
            )
        return await original(**kwargs)

    spec.handler = search
    return registry


class ChatReplTests(unittest.IsolatedAsyncioTestCase):
    async def test_xhs_login_permission_opens_qr_then_resumes_search(self):
        class LoginAwareXHS:
            logged_in = False

            async def search_feeds(self, keyword, max_notes=12, _idempotency_key=""):
                if not self.logged_in:
                    raise XHSMCPError(
                        "XHS_MCP_NOT_LOGGED_IN: 未登录",
                        code="XHS_MCP_NOT_LOGGED_IN",
                    )
                return {
                    "items": [
                        {
                            "note_id": "n1",
                            "title": "游戏本推荐",
                            "text": "联想拯救者 Y9000P 游戏本推荐",
                            "url": "https://www.xiaohongshu.com/explore/n1",
                            "captured_at": "2026-09-19T00:00:00+00:00",
                        }
                    ]
                }

        xhs = LoginAwareXHS()
        registry = build_mock_registry()
        register_xhs_tools(registry, xhs)
        manager = ConversationManager(EviPickAgent(registry))
        messages = iter(
            ["预算10000元，请去小红书搜索游戏本", "允许", "/quit"]
        )
        output = []

        def complete_login(**kwargs):
            xhs.logged_in = True

        with patch(
            "evipick_agent.chat.run_xhs_login_flow", side_effect=complete_login
        ) as login:
            await run_repl(
                manager,
                input_fn=lambda prompt: next(messages),
                output_fn=output.append,
            )

        rendered = "\n".join(output)
        self.assertIn("是否允许我打开小红书登录二维码", rendered)
        self.assertIn("现在获取并打开小红书登录二维码", rendered)
        self.assertIn("联想拯救者 Y9000P", rendered)
        self.assertNotIn("[校验未通过]", rendered)
        login.assert_called_once()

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

    async def test_permission_opens_mainland_jd_login_before_query(self):
        messages = iter(["预算1000，在京东推荐降噪蓝牙耳机", "允许", "/quit"])
        output = []
        manager = ConversationManager(
            EviPickAgent(consent_gated_mock_registry(), data_source="jd_browser_playwright")
        )
        with patch("evipick_agent.chat.has_saved_login_state", return_value=False), patch(
            "evipick_agent.chat.run_login_flow", return_value=0
        ) as login:
            await run_repl(
                manager,
                input_fn=lambda prompt: next(messages),
                output_fn=output.append,
            )
        rendered = "\n".join(output)
        self.assertIn("是否允许我打开京东", rendered)
        self.assertIn("专用京东大陆站登录窗口", rendered)
        self.assertIn("漫步者", rendered)
        login.assert_called_once()

    async def test_permission_reuses_saved_login_without_opening_window(self):
        messages = iter(["预算1000，在京东推荐降噪蓝牙耳机", "允许", "/quit"])
        output = []
        manager = ConversationManager(
            EviPickAgent(consent_gated_mock_registry(), data_source="jd_browser_playwright")
        )
        with patch("evipick_agent.chat.has_saved_login_state", return_value=True), patch(
            "evipick_agent.chat.run_login_flow", return_value=0
        ) as login:
            await run_repl(
                manager,
                input_fn=lambda prompt: next(messages),
                output_fn=output.append,
            )
        self.assertIn("检测到已保存的京东登录态", "\n".join(output))
        login.assert_not_called()


if __name__ == "__main__":
    unittest.main()
