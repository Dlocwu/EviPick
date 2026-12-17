from __future__ import annotations

import asyncio
import base64
import binascii
import os
import platform
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

from .tools.xhs_mcp import XHSMCPError, XHSMCPTools

InputFunction = Callable[[str], str]
OutputFunction = Callable[[str], None]


def run_xhs_login_flow(
    input_fn: InputFunction = input,
    output_fn: OutputFunction = print,
    client: Optional[XHSMCPTools] = None,
) -> None:
    """获取 MCP 二维码，在本地打开后验证扫码结果。"""
    xhs = client or XHSMCPTools()
    if asyncio.run(xhs.check_login_status()):
        output_fn("小红书登录态仍然有效，无需重复扫码。")
        return

    response = asyncio.run(xhs.get_login_qrcode())
    image, mime_type = _extract_qr_image(response)
    suffix = ".jpg" if mime_type == "image/jpeg" else ".png"
    handle = tempfile.NamedTemporaryFile(prefix="evipick-xhs-login-", suffix=suffix, delete=False)
    qr_path = Path(handle.name)
    try:
        handle.write(image)
        handle.close()
        opened = _open_image(qr_path)
        if opened:
            output_fn("登录二维码已打开，请使用小红书 App 扫码并在手机上确认。")
        else:
            output_fn("无法自动打开二维码，请手动打开：%s" % qr_path)
        input_fn("完成扫码并确认登录后，按回车继续：")
        if not asyncio.run(xhs.check_login_status()):
            raise XHSMCPError(
                "XHS_MCP_NOT_LOGGED_IN: 扫码尚未完成或二维码已过期",
                code="XHS_MCP_NOT_LOGGED_IN",
            )
        output_fn("小红书登录成功，将继续刚才的检索。")
    finally:
        try:
            qr_path.unlink()
        except OSError:
            pass


def _extract_qr_image(response: Any) -> Tuple[bytes, str]:
    content = response.get("content", []) if isinstance(response, dict) else []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "image":
            continue
        encoded = str(block.get("data") or "").strip()
        if not encoded:
            continue
        if "," in encoded and encoded.startswith("data:image/"):
            encoded = encoded.split(",", 1)[1]
        try:
            image = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            continue
        if image:
            return image, str(block.get("mimeType") or "image/png")
    raise XHSMCPError(
        "XHS_MCP_PROTOCOL_ERROR: login QR response contains no image",
        code="XHS_MCP_PROTOCOL_ERROR",
    )


def _open_image(path: Path) -> bool:
    try:
        system = platform.system()
        if system == "Darwin":
            command = ["open", str(path)]
        elif system == "Windows":
            getattr(os, "startfile")(str(path))
            return True
        else:
            command = ["xdg-open", str(path)]
        completed = subprocess.run(
            command,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return completed.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
