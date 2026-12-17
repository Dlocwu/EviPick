from __future__ import annotations

import argparse
import asyncio
import json
import os
from typing import Callable, Optional

from .agent import build_runtime_agent
from .conversation import ConversationManager
from .env import load_dotenv
from .jd_login import has_saved_login_state, run_login_flow
from .xhs_login import run_xhs_login_flow
from .identity import CLIIdentity, bind_cli_identity, resolve_cli_identity
from .observability import configure_logging, logger, safe_error, set_verbose
from .storage.mysql import MySQLIdentityRepository, MySQLSessionRepository

InputFunction = Callable[[str], str]
OutputFunction = Callable[[str], None]


async def run_repl(
    manager: ConversationManager,
    data_source: str = "自定义",
    show_trace: bool = False,
    input_fn: InputFunction = input,
    output_fn: OutputFunction = print,
    verbose: bool = False,
    reasoning_mode: str = "规则降级模式",
    identity: Optional[CLIIdentity] = None,
) -> None:
    session_id: Optional[str] = None
    trace_enabled = show_trace
    output_fn("EviPick 选品决策 Agent")
    output_fn("数据源：%s" % data_source)
    output_fn("推理模式：%s" % reasoning_mode)
    if identity is not None:
        output_fn("用户身份：%s" % identity.label)
    output_fn("直接输入消息；输入 /help 查看命令。对话内容由 Agent Loop 处理。")
    while True:
        try:
            message = input_fn("你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            output_fn("\n会话已结束。")
            return
        if not message:
            continue
        if message.startswith("/"):
            action = _handle_command(
                message, manager, session_id, trace_enabled, output_fn, identity
            )
            if action == "quit":
                output_fn("会话已结束。")
                return
            if action == "new":
                session_id = None
            elif action == "trace_on":
                trace_enabled = True
            elif action == "trace_off":
                trace_enabled = False
            elif action == "log_on":
                set_verbose(True)
            elif action == "log_off":
                set_verbose(False)
            continue
        try:
            if manager.should_launch_xhs_login(session_id, message):
                output_fn("\nEviPick > 好的，我现在获取并打开小红书登录二维码。")
                try:
                    # 登录助手会为 MCP 调用创建短生命周期事件循环，并等待终端输入。
                    # 应在当前 REPL 的 asyncio 循环之外运行，避免嵌套调用 asyncio.run()。
                    await asyncio.to_thread(
                        run_xhs_login_flow,
                        input_fn=input_fn,
                        output_fn=output_fn,
                    )
                except Exception as exc:
                    output_fn("\n[小红书登录失败] %s\n" % safe_error(exc))
                    continue
            if manager.should_launch_jd_login(session_id, message):
                if has_saved_login_state():
                    output_fn("\nEviPick > 检测到已保存的京东登录态，将直接在后台查询。")
                else:
                    output_fn("\nEviPick > 好的，我现在打开 EviPick 专用京东大陆站登录窗口。")
                    try:
                        run_login_flow(input_fn=input_fn, output_fn=output_fn)
                    except Exception as exc:
                        output_fn("\n[京东登录窗口打开失败] %s\n" % safe_error(exc))
                        continue
            result = await manager.chat(
                message,
                session_id,
                user_id=identity.user_id if identity is not None else None,
            )
            session_id = result.session_id
            output_fn("\nEviPick > %s\n" % result.response.answer)
            if trace_enabled:
                output_fn(
                    "[trace] %s\n"
                    % json.dumps(result.response.trace, ensure_ascii=False, indent=2)
                )
            if not result.response.verified:
                codes = ", ".join(issue.code for issue in result.response.issues)
                output_fn("[校验未通过] %s\n" % (codes or "UNKNOWN"))
        except Exception as exc:
            # 绝不打印模型服务响应正文、请求头或凭据。
            output_fn("\n[请求失败] %s\n" % safe_error(exc))


def _handle_command(
    command: str,
    manager: ConversationManager,
    session_id: Optional[str],
    trace_enabled: bool,
    output_fn: OutputFunction,
    identity: Optional[CLIIdentity] = None,
) -> str:
    normalized = command.strip().lower()
    if normalized in {"/quit", "/exit", "/q"}:
        return "quit"
    if normalized == "/new":
        output_fn("已开始新会话。")
        return "new"
    if normalized == "/help":
        output_fn(
            "可用命令：\n"
            "  /new        开始新会话\n"
            "  /history    查看当前会话历史\n"
            "  /session    查看当前会话 ID\n"
            "  /whoami    查看当前 CLI 用户身份\n"
            "  /trace on   显示执行轨迹\n"
            "  /trace off  隐藏执行轨迹\n"
            "  /log on     显示详细调用日志\n"
            "  /log off    仅保留关键生命周期日志\n"
            "  /quit       退出"
        )
        return "continue"
    if normalized == "/session":
        output_fn("当前会话：%s" % (session_id or "尚未开始"))
        return "continue"
    if normalized == "/whoami":
        output_fn("当前身份：%s" % (identity.label if identity else "匿名会话"))
        return "continue"
    if normalized == "/history":
        if not session_id:
            output_fn("当前还没有对话记录。")
            return "continue"
        summary = manager.session_summary(session_id)
        turns = summary.get("turns", [])
        if not turns:
            output_fn("当前还没有对话记录。")
            return "continue"
        lines = []
        for turn in turns:
            lines.append("%d. 你：%s" % (turn["turn_id"], turn["user"]))
            lines.append("   EviPick：%s" % turn["assistant"])
        output_fn("\n".join(lines))
        return "continue"
    if normalized == "/trace on":
        output_fn("执行轨迹已开启。")
        return "trace_on"
    if normalized == "/trace off":
        output_fn("执行轨迹已关闭。")
        return "trace_off"
    if normalized == "/log on":
        output_fn("详细调用日志已开启（密钥和签名会自动隐藏）。")
        return "log_on"
    if normalized == "/log off":
        output_fn("详细调用日志已关闭，已恢复为关键生命周期日志。")
        return "log_off"
    output_fn("未知命令。输入 /help 查看可用命令。")
    return "continue"


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="EviPick interactive multi-turn CLI")
    parser.add_argument("--mock", action="store_true", help="使用本地 Mock 商品数据")
    parser.add_argument("--source", "--jd-source", dest="jd_source", choices=["ebay", "hybrid", "browser"], help="覆盖 EVIPICK_COMMERCE_SOURCE")
    llm_group = parser.add_mutually_exclusive_group()
    llm_group.add_argument("--llm", dest="use_llm", action="store_true", help="启用 LLM（默认行为，保留该参数用于兼容）")
    llm_group.add_argument("--no-llm", dest="use_llm", action="store_false", help="关闭 LLM，仅用规则降级")
    parser.set_defaults(use_llm=True)
    parser.add_argument("--trace", action="store_true", help="默认显示执行轨迹")
    parser.add_argument("-v", "--verbose", action="store_true", help="实时打印脱敏调用日志")
    parser.add_argument(
        "--profile",
        default=os.environ.get("EVIPICK_CLI_PROFILE", "default"),
        help="本地 CLI 身份档案名称；它不是联网认证",
    )
    args = parser.parse_args()
    configure_logging(args.verbose)
    use_llm = args.use_llm
    agent = build_runtime_agent(
        use_llm=use_llm,
        use_mock=args.mock,
        jd_source=args.jd_source,
    )
    mysql_url = os.environ.get("EVIPICK_MYSQL_URL", "").strip()
    identity = resolve_cli_identity(args.profile)
    repository = MySQLSessionRepository(mysql_url) if mysql_url else None
    if mysql_url:
        identity_repository = MySQLIdentityRepository(mysql_url)
        identity_repository.initialize()
        identity = bind_cli_identity(identity, identity_repository)
        logger("startup").info(
            "persistence.ready backend=mysql user_id=%s qdrant_configured=%s",
            identity.user_id,
            bool(os.environ.get("EVIPICK_QDRANT_URL", "").strip()),
        )
    else:
        logger("startup").warning(
            "persistence.disabled sessions=memory long_term_memory=disabled "
            "reason=EVIPICK_MYSQL_URL_not_configured"
        )
    manager = ConversationManager(agent, repository=repository)
    if os.environ.get("EVIPICK_PERSONA_MODE", "").strip().lower() in {"1", "true", "yes", "on"}:
        from .persona_flow import PersonaFlow
        from .persona_metrics import get_default_metrics_store

        manager = PersonaFlow(manager, metrics=get_default_metrics_store())
    source = "本地 Mock" if args.mock else agent.data_source
    reasoning = "LLM Goal 解析 + LLM 动态 Planner" if use_llm else "规则/模板降级"
    asyncio.run(
        run_repl(
            manager,
            data_source=source,
            show_trace=args.trace,
            verbose=args.verbose,
            reasoning_mode=reasoning,
            identity=identity,
        )
    )


if __name__ == "__main__":
    main()
