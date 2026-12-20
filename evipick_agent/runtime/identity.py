from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Mapping,
    Optional,
    Protocol,
)


class IdentityRepository(Protocol):
    def resolve_or_create(self, provider: str, external_subject: str) -> str:
        ...


@dataclass(frozen=True)
class CLIIdentity:
    user_id: str
    profile: str
    verified: bool
    source: str

    @property
    def label(self) -> str:
        kind = "已认证账号" if self.verified else "本地设备身份"
        return "%s:%s (%s)" % (self.profile, self.user_id[:8], kind)


def resolve_cli_identity(
    profile: str = "default",
    environ: Optional[Mapping[str, str]] = None,
    identity_root: Optional[Path] = None,
) -> CLIIdentity:
    """解析稳定的本地身份，但不把它伪装成认证身份。

    EVIPICK_CLI_USER_ID 是开发环境或服务端下发的覆盖值。普通本地 CLI 会获得
    一个以 0600 权限持久化的随机 UUID。未来的设备登录流程可以用经过验证的
    服务端主体映射替换此文件。
    """
    env = dict(os.environ if environ is None else environ)
    clean_profile = _profile(profile or env.get("EVIPICK_CLI_PROFILE", "default"))
    explicit = env.get("EVIPICK_CLI_USER_ID", "").strip()
    if explicit:
        return CLIIdentity(_uuid(explicit), clean_profile, False, "environment")

    root = identity_root or Path(
        env.get("EVIPICK_IDENTITY_DIR", str(Path.home() / ".evipick" / "identities"))
    )
    path = root / (clean_profile + ".json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        user_id = _uuid(str(data.get("user_id", "")))
        return CLIIdentity(
            user_id,
            clean_profile,
            False,
            "profile",
        )
    except FileNotFoundError:
        pass
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("invalid CLI identity profile: %s" % path) from exc

    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    user_id = str(uuid.uuid4())
    payload = {
        "version": 1,
        "profile": clean_profile,
        "user_id": user_id,
        "verified": False,
        "source": "local_device",
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    return CLIIdentity(user_id, clean_profile, False, "local_device")


def bind_cli_identity(
    identity: CLIIdentity,
    repository: IdentityRepository,
) -> CLIIdentity:
    """将本地主体映射到内部 ID，但不宣称该身份已经认证。"""
    if identity.verified:
        return identity
    user_id = repository.resolve_or_create("cli_local", identity.user_id)
    return CLIIdentity(user_id, identity.profile, False, "mysql_cli_local")


def _profile(value: str) -> str:
    clean = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", clean):
        raise ValueError("profile must contain 1-32 lowercase letters, numbers, _ or -")
    return clean


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError) as exc:
        raise ValueError("user_id must be a UUID") from exc
