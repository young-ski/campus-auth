"""全局夹具：测试永远别碰真实的系统钥匙串。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from campus_auth import credentials


@pytest.fixture(autouse=True)
def _no_keyring(monkeypatch) -> None:
    """默认当钥匙串不可用；要用的测试自己把 `_backend` 换成假实现。"""
    monkeypatch.setattr(credentials, "_backend", lambda: None)


@pytest.fixture(autouse=True)
def _isolate_self_session(monkeypatch, tmp_path) -> None:
    """别让测试把自助服务会话写进真实的 LocalAppData。"""
    monkeypatch.setenv("CAMPUS_AUTH_SESSION_FILE", str(tmp_path / "self-session.json"))
