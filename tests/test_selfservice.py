"""自助服务客户端：登录、验证码、概览、终端、上网记录。"""

from __future__ import annotations

import hashlib

import pytest
from fake_selfservice import BASE, FakeSelfTransport

from campus_auth.selfservice import (
    CaptchaRequired,
    SelfServiceAuthError,
    SelfServiceClient,
    parse_login_page,
)


def client(fake: FakeSelfTransport) -> SelfServiceClient:
    return SelfServiceClient(BASE, transport=fake)


def logged_in(fake: FakeSelfTransport) -> SelfServiceClient:
    service = client(fake)
    service.login("0814", "pw", captcha="1234")
    return service


def test_login_page_parses_action_and_hidden_captcha() -> None:
    page = parse_login_page(
        '<form action="/Self/login/verify;jsessionid=X">'
        '<input name="checkcode" value="N1">'
        '<div class="form-group hide" id="randomDiv"></div></form>'
    )
    assert page.action == "/Self/login/verify;jsessionid=X"
    assert page.checkcode == "N1"
    assert page.captcha_required is False


def test_login_posts_md5_password_and_captcha() -> None:
    fake = FakeSelfTransport()
    client(fake).login("0814", "pw", captcha="1234")
    assert fake.logged_in
    form = fake.forms[-1]
    assert form["account"] == "0814"
    assert form["password"] == hashlib.md5(b"pw").hexdigest()
    assert form["code"] == "1234"
    assert form["checkcode"] == "NONCE"


def test_login_asks_for_captcha_then_retries() -> None:
    fake = FakeSelfTransport()
    seen: list[bytes] = []

    def ask(image: bytes, _message: str) -> str:
        seen.append(image)
        return "1234"

    client(fake).login("0814", "pw", on_captcha=ask)
    assert seen
    assert fake.logged_in
    assert len(fake.forms) == 2
    assert fake.forms[-1]["checkcode"] == "NONCE2"


def test_login_without_captcha_raises_with_image() -> None:
    fake = FakeSelfTransport()
    with pytest.raises(CaptchaRequired) as caught:
        client(fake).login("0814", "pw")
    assert caught.value.image
    assert "验证码" in str(caught.value)


def test_wrong_captcha_is_reported() -> None:
    fake = FakeSelfTransport()
    with pytest.raises(CaptchaRequired):
        client(fake).login("0814", "pw", on_captcha=lambda _image, _msg: "0000")


def test_account_error_is_not_treated_as_captcha() -> None:
    fake = FakeSelfTransport(auth_error=True)
    with pytest.raises(SelfServiceAuthError):
        client(fake).login("0814", "pw", captcha="1234")


def test_devices_parses_known_fields() -> None:
    devices = logged_in(FakeSelfTransport()).devices()
    assert [device.session_id for device in devices] == ["9001", "9002"]
    assert devices[0].terminal_type == "PC"
    assert devices[0].mac == "AABBCCDDEEFF"


def test_kick_posts_session_id() -> None:
    fake = FakeSelfTransport()
    ok, message = logged_in(fake).kick("9002")
    assert ok is True
    assert message == "已下线"
    assert fake.kicked == ["9002"]


def test_info_parses_dashboard_and_operator() -> None:
    info = logged_in(FakeSelfTransport()).info()
    assert info.account == "0814"
    assert info.status == "正常"
    assert info.plan == "校园套餐"
    assert info.balance == "25.50 元"
    assert info.operator_account == "telecom-01"
    assert info.operator_bound is True
    assert info.anomaly == ""


def test_usage_parses_summary_and_rows() -> None:
    report = logged_in(FakeSelfTransport()).usage("2026-01-01", "2026-01-31")
    assert report.total == 2
    assert report.summary.domestic_down_mb == 20
    assert report.summary.international_up_mb == 1.5
    assert len(report.rows) == 2
    assert report.truncated is False
