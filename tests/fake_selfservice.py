"""假的 Dr.COM 自助服务：登录页、验证码、dashboard、终端、上网记录。"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Mapping

from campus_auth.transport import Response

BASE = "http://10.210.213.209:8080/Self/"
PNG = b"\x89PNG\r\n\x1a\nfake-captcha"

LOGIN_HTML = """\
<html><body>
<form action="/Self/login/verify;jsessionid=TEST" method="post">
  <input type="text" name="foo"/>
  <input type="password" name="bar"/>
  <input type="hidden" name="checkcode" value="NONCE"/>
  <input type="text" name="account"/>
  <input type="password" name="password"/>
  <div class="form-group hide" id="randomDiv"><input name="code"/></div>
</form>
</body></html>
"""

LOGIN_ERROR_HTML = """\
<html><body>
<form action="/Self/login/verify;jsessionid=TEST2" method="post">
  <input type="hidden" name="checkcode" value="NONCE2"/>
  <div class="form-group" id="randomDiv"><input name="code"/></div>
</form>
<script>$(function(){})('验证码错误！');</script>
</body></html>
"""

LOGIN_AUTH_ERROR_HTML = """\
<html><body>
<form action="/Self/login/verify;jsessionid=TEST3" method="post">
  <input type="hidden" name="checkcode" value="NONCE3"/>
</form>
<script>$(function(){})('账号或密码出现错误！');</script>
</body></html>
"""

DASHBOARD_HTML = """\
<html><body>
<div class="row"><label>账号：</label><div>0814</div></div>
<div class="row"><label>状态：</label><span class="label">正常</span></div>
<dl><dt>25.50 元</dt><dd>账户余额</dd></dl>
<dl><dt>校园套餐</dt><dd>套餐</dd></dl>
<dl><dt>包月</dt><dd>计费方式</dd></dl>
<dl><dt>12 小时</dt><dd>已用时长</dd></dl>
<dl><dt>100 小时</dt><dd>可用时长</dd></dl>
</body></html>
"""

OPERATOR_HTML = """\
<html><body>
<input name="FLDEXTRA1" value="telecom-01"/>
<input name="FLDEXTRA3" value="cmcc-01"/>
<input name="FLDEXTRA4" value=""/>
</body></html>
"""

PERSON_HTML = """\
<html><body><input name="userCompany" value="N/A"></body></html>
"""

USAGE_PAYLOAD = {
    "total": 2,
    "summary": {
        "INTERNETUPFLOW": "1.5",
        "INTERNETDOWNFLOW": "2",
        "CHINANETUPFLOW": "10",
        "CHINANETDOWNFLOW": "20",
    },
    "rows": [
        {
            "loginTime": "2026-01-01 10:00:00",
            "logoutTime": "2026-01-01 12:00:00",
            "ip": "10.138.14.27",
            "mac": "AABBCCDDEEFF",
            "upFlow": "1",
            "downFlow": "2",
            "useTime": "7200",
            "terminalType": "#PC",
        },
        {
            "loginTime": "2026-01-02 10:00:00",
            "logoutTime": "",
            "ip": "10.138.14.28",
            "mac": "112233445566",
            "upFlow": "3",
            "downFlow": "4",
            "useTime": "60",
            "terminalType": "#PHONE",
        },
    ],
}


class FakeSelfTransport:
    def __init__(
        self,
        *,
        code: str = "1234",
        require_captcha: bool = True,
        auth_error: bool = False,
        devices: list[dict] | None = None,
        usage: dict | None = None,
        dashboard_html: str | None = None,
    ) -> None:
        self.code = code
        self.require_captcha = require_captcha
        self.auth_error = auth_error
        self.logged_in = False
        self.calls: list[str] = []
        self.forms: list[dict[str, str]] = []
        self.kicked: list[str] = []
        self.devices = devices or [
            {
                "sessionId": "9001",
                "ip": "10.138.14.27",
                "mac": "AABBCCDDEEFF",
                "loginTime": "2026-01-01 10:00:00",
                "useTime": "7200",
                "upFlow": "1",
                "downFlow": "2",
                "terminalType": "#PC",
            },
            {
                "sessionId": "9002",
                "ip": "10.138.14.28",
                "mac": "112233445566",
                "loginTime": "2026-01-01 09:00:00",
                "useTime": "60",
                "upFlow": "3",
                "downFlow": "4",
                "terminalType": "#PHONE",
            },
        ]
        self.usage = usage or USAGE_PAYLOAD
        self.dashboard_html = dashboard_html or DASHBOARD_HTML

    def send(
        self,
        url: str,
        *,
        data: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 0,
        limit: int = 0,
        allow_redirects: bool = True,
    ) -> Response:
        self.calls.append(url)
        path = urllib.parse.urlsplit(url).path.split(";", 1)[0]
        if path.endswith("/Self/login/"):
            return Response(200, LOGIN_HTML, {}, url)
        if path.endswith("/Self/login/randomCode"):
            return Response(200, "", {}, url, PNG)
        if path.endswith("/Self/login/verify"):
            form = {
                key: values[0]
                for key, values in urllib.parse.parse_qs((data or b"").decode()).items()
            }
            self.forms.append(form)
            code = form.get("code", "")
            if self.auth_error:
                return Response(200, LOGIN_AUTH_ERROR_HTML, {}, url)
            if self.require_captcha and code != self.code:
                return Response(200, LOGIN_ERROR_HTML, {}, url)
            self.logged_in = True
            return Response(200, self.dashboard_html, {}, BASE + "dashboard")
        if not self.logged_in:
            return Response(200, LOGIN_HTML, {}, url)
        if path.endswith("/Self/dashboard"):
            return Response(200, self.dashboard_html, {}, url)
        if path.endswith("/Self/dashboard/getOnlineList"):
            return Response(200, json.dumps(self.devices), {}, url)
        if path.endswith("/Self/dashboard/tooffline"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            self.kicked.append((query.get("sessionid") or [""])[0])
            return Response(200, '{"success":true,"msg":"已下线"}', {}, url)
        if path.endswith("/Self/service/operatorId"):
            return Response(200, OPERATOR_HTML, {}, url)
        if path.endswith("/Self/setting/personList"):
            return Response(200, PERSON_HTML, {}, url)
        if path.endswith("/Self/bill/getUserOnlineLog"):
            return Response(200, json.dumps(self.usage), {}, url)
        return Response(404, "not found", {}, url)
