from __future__ import annotations

import subprocess
import sqlite3
import time
from pathlib import Path
from typing import Callable, List, Optional

from .env import load_dotenv
from .tools.jd_browser import JDBrowserConfig


def has_saved_login_state(config: Optional[JDBrowserConfig] = None) -> bool:
    """在不读取 Cookie 值的情况下检查是否存在未过期的京东认证 Cookie。"""
    resolved = config or JDBrowserConfig.from_env()
    profile_dir = Path(
        resolved.profile_dir or str(Path.home() / ".evipick" / "browser" / "jd")
    )
    cookie_paths = [
        profile_dir / "Default" / "Cookies",
        profile_dir / "Default" / "Network" / "Cookies",
    ]
    chromium_now = int((time.time() + 11644473600) * 1_000_000)
    for cookie_path in cookie_paths:
        if not cookie_path.is_file():
            continue
        try:
            connection = sqlite3.connect(
                "file:%s?mode=ro" % cookie_path.as_posix(),
                uri=True,
                timeout=1.0,
            )
            try:
                rows = connection.execute(
                    "SELECT DISTINCT name FROM cookies "
                    "WHERE host_key LIKE ? AND name IN ('pin','thor') "
                    "AND expires_utc > ?",
                    ("%jd.com", chromium_now),
                ).fetchall()
            finally:
                connection.close()
            if {str(row[0]) for row in rows} >= {"pin", "thor"}:
                return True
        except sqlite3.Error:
            continue
    return False


def _run(command: List[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(command, text=True, check=check)


def run_login_flow(
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> int:
    load_dotenv()
    config = JDBrowserConfig.from_env()
    profile_dir = config.profile_dir or str(Path.home() / ".evipick" / "browser" / "jd")
    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    login_session = (config.session_name[:40] + "-login").strip("-")

    for session in (config.session_name, login_session):
        _run(
            [config.cli_path, "-s=%s" % session, "close"],
            check=False,
        )

    command = [
        config.cli_path,
        "-s=%s" % login_session,
        "open",
        config.homepage,
        "--browser",
        config.browser,
        "--headed",
        "--persistent",
        "--profile",
        profile_dir,
        "--idle-timeout",
        "0",
    ]
    try:
        _run(command)
        output_fn("\n已打开 EviPick 专用京东大陆站浏览器。")
        output_fn("请在该窗口中登录京东，并确认 www.jd.com 能正常显示。")
        input_fn("完成登录后回到这里按 Enter，EviPick 将关闭可见窗口并保存登录态：")
    finally:
        _run(
            [config.cli_path, "-s=%s" % login_session, "close"],
            check=False,
        )
    output_fn("京东大陆站登录态已保存。现在继续原来的查询。")
    return 0


def main() -> int:
    return run_login_flow()


if __name__ == "__main__":
    raise SystemExit(main())
