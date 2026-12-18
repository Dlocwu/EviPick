from __future__ import annotations

import os
from pathlib import Path
from typing import MutableMapping, Optional


def load_dotenv(
    path: Optional[Path] = None,
    environ: Optional[MutableMapping[str, str]] = None,
) -> bool:
    """加载简单的 KEY=VALUE 配置，但不覆盖已有环境变量。"""
    target = path or (Path(__file__).resolve().parent.parent / ".env")
    env = os.environ if environ is None else environ
    if not target.is_file():
        return False
    file_values = {}
    for line_number, raw_line in enumerate(target.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ValueError("invalid .env entry on line %d" % line_number)
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or not key.replace("_", "").isalnum() or key[0].isdigit():
            raise ValueError("invalid .env key on line %d" % line_number)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        # 在同一个 dotenv 文件中，最后一次声明生效；进程中已有的环境变量
        # 仍然比文件内的任何配置具有更高优先级。
        file_values[key] = value
    for key, value in file_values.items():
        env.setdefault(key, value)
    return True
