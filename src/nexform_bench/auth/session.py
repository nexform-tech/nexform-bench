# -*- coding: utf-8 -*-
"""登录会话（只存内存，不落盘）。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class UserSession:
    username: str
    display_name: str
    token: str
    server_url: str
    issued_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    user_id: str = ""
    role: str = ""

    @property
    def expired(self) -> bool:
        return bool(self.expires_at) and time.time() >= self.expires_at

    @property
    def is_admin(self) -> bool:
        """服务器 role=ADMIN 才允许进入手动测试模式。"""
        return self.role.strip().upper() == "ADMIN"

    def __str__(self) -> str:
        return self.display_name or self.username
