"""自助服务会话缓存：复用、过期、命令层接线。"""

from __future__ import annotations

import json
import time
import urllib.parse
from http.cookiejar import Cookie, CookieJar
from pathlib import Path

import pytest
from fake_selfservice import (
    BASE,
    DASHBOARD_HTML,
    LOGIN_ERROR_HTML,
    LOGIN_HTML,
    USAGE_PAYLOAD,
)

from campus_auth import cli, net
from campus_auth.commands import selfservice as selfservice_cmd
from campus_auth.selfservice import SelfServiceClient, SessionStore
from campus_auth.transport import Response

IP = "10.138.14.27"


class SessionTransport:
    """带 CookieJar 的假门户：没有 JSESSIONID 就回登录页。"""

    def __init__(self) -> None:
        self.cookies = CookieJar()
        self.login_pages = 0
        self.login_posts = 0

    def _set_cookie(self) -> None:
        self.cookies.set_cookie(
            Cookie(
                version=0,
                name="JSESSIONID",
                value="test-session",
                port=None,
                port_specified=False,
                domain="10.210.213.209",
                domain_specified=False,
                domain_initial_dot=False,
                path="/Self/",
                path_specified=True,
                secure=False,
                expires=None,
                discard=True,
                comment=None,
                comment_url=None,
                rest={},
                rfc2109=False,
            )
        )

    def _has_cookie(self) -> bool:
        return any(cookie.name == "JSESSIONID" for cookie in self.cookies)

    def send(
        self,
        url: str,
        *,
        data: bytes | None = None,
        headers=None,
        timeout: float = 0,
        limit: int = 0,
        allow_redirects: bool = True,
    ) -> Response:
        path = urllib.parse.urlsplit(url).path.split(";", 1)[0]
        if path.endswith("/Self/login/"):
            self.login_pages += 1
            return Response(200, LOGIN_HTML, {}, url)
        if path.endswith("/Self/login/verify"):
            self.login_posts += 1
            form = {
                key: values[0]
                for key, values in urllib.parse.parse_qs((data or b"").decode()).items()
            }
            if form.get("code") != "1234":
                return Response(200, LOGIN_ERROR_HTML, {}, url)
            self._set_cookie()
            return Response(200, DASHBOARD_HTML, {}, BASE + "dashboard")
        if not self._has_cookie():
            return Response(200, LOGIN_HTML, {}, url)
        if path.endswith("/Self/dashboard"):
            return Response(200, DASHBOARD_HTML, {}, url)
        if path.endswith("/Self/dashboard/getOnlineList"):
            return Response(200, "[]", {}, url)
        if path.endswith("/Self/service/operatorId"):
            return Response(200, "<html></html>", {}, url)
        if path.endswith("/Self/setting/personList"):
            return Response(200, "<html></html>", {}, url)
        if path.endswith("/Self/bill/getUserOnlineLog"):
            return Response(200, json.dumps(USAGE_PAYLOAD), {}, url)
        return Response(404, "not found", {}, url)


def test_store_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    first = SessionTransport()
    first._set_cookie()
    store = SessionStore(path, ttl=60)
    assert store.save(BASE, "0814", first) is True
    second = SessionTransport()
    assert store.restore(BASE, "0814", second) is True
    assert second._has_cookie()


def test_store_rejects_expired_and_other_account(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    first = SessionTransport()
    first._set_cookie()
    store = SessionStore(path, ttl=60)
    store.save(BASE, "0814", first)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["saved_at"] = time.time() - 120
    path.write_text(json.dumps(data), encoding="utf-8")
    assert store.restore(BASE, "0814", SessionTransport()) is False

    data["saved_at"] = time.time()
    path.write_text(json.dumps(data), encoding="utf-8")
    assert store.restore(BASE, "9999", SessionTransport()) is False


def test_client_reuses_session_without_login_page(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "session.json", ttl=60)
    first = SessionTransport()
    SelfServiceClient(BASE, transport=first, session=store).login("0814", "pw", captcha="1234")
    assert first.login_pages == 1

    second = SessionTransport()
    SelfServiceClient(BASE, transport=second, session=store).login("0814", "pw")
    assert second.login_pages == 0
    assert second.login_posts == 0


def test_client_no_session_forces_login(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "session.json", ttl=60)
    first = SessionTransport()
    client = SelfServiceClient(BASE, transport=first, session=store)
    client.login("0814", "pw", captcha="1234")
    second = SessionTransport()
    SelfServiceClient(BASE, transport=second, session=store).login(
        "0814", "pw", captcha="1234", use_session=False
    )
    assert second.login_pages == 1


@pytest.fixture
def campus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CAMPUS_AUTH_PASSWORD", raising=False)
    config = tmp_path / "cfg.toml"
    config.write_text('adapter = "huuc"\naccount = "0814"\npassword = "pw"\n', encoding="utf-8")
    monkeypatch.setenv("CAMPUS_AUTH_CONFIG", str(config))
    monkeypatch.setattr(net, "local_ip", lambda *a, **k: IP)
    monkeypatch.setattr(net, "local_mac", lambda ip=None: "aabbccddeeff")
    monkeypatch.setattr(net, "current_ssid", lambda: "UCSIG")
    return tmp_path


def test_devices_reuses_cached_session(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    shared = SessionTransport()

    def factory(url: str, **kwargs) -> SelfServiceClient:
        kwargs.pop("verify_tls", None)
        return SelfServiceClient(url, transport=shared, **kwargs)

    monkeypatch.setattr(selfservice_cmd, "SelfServiceClient", factory)
    session_file = campus / "session.json"
    assert (
        cli.main(
            [
                "devices",
                "--captcha",
                "1234",
                "--session-file",
                str(session_file),
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert shared.login_pages == 1

    # 第二次不传验证码：能复用缓存就不该再碰登录页
    assert cli.main(["devices", "--session-file", str(session_file), "--json"]) == 0
    assert shared.login_pages == 1
