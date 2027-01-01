"""Dr.COM 自助服务（`/Self/`）：账号概览、在线终端、上网记录。

和 eportal 认证是两套东西：这里走表单登录、MD5 密码、Cookie 会话，页面一半是
HTML、一半是 JSON。所以单独放一个模块，别塞进 `Portal` / `Adapter`。

本模块只做协议和解析，不打印、不读 stdin；验证码交回命令层处理。
"""

from __future__ import annotations

import contextlib
import hashlib
import html as html_module
import json
import os
import re
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from typing import Any

from .errors import (
    EXIT_CONFIG,
    EXIT_REJECTED,
    CampusAuthError,
    ConfigError,
    ParseError,
)
from .transport import Response, Transport, UrllibTransport

SELF_MAX_BODY = 500_000
ENV_SESSION_FILE = "CAMPUS_AUTH_SESSION_FILE"


class SelfServiceError(CampusAuthError):
    """自助服务拒绝、页面改版或会话过期。"""

    exit_code = EXIT_REJECTED


class SelfServiceAuthError(SelfServiceError):
    """账号密码不对。"""


class CaptchaRequired(SelfServiceError):
    """需要人工看验证码；图片在 `image` 里。"""

    exit_code = EXIT_CONFIG

    def __init__(self, image: bytes, message: str = "需要验证码") -> None:
        super().__init__(message)
        self.image = image


@dataclass(frozen=True)
class LoginPage:
    action: str
    checkcode: str
    captcha_required: bool


@dataclass
class Device:
    session_id: str = ""
    ip: str = ""
    mac: str = ""
    login_time: str = ""
    use_time: str = ""
    up_flow: str = ""
    down_flow: str = ""
    terminal_type: str = ""
    current: bool = False


@dataclass
class AccountInfo:
    account: str = ""
    name: str = ""
    status: str = ""
    plan: str = ""
    billing: str = ""
    balance: str = ""
    used_time: str = ""
    available_time: str = ""
    operator_account: str = ""
    operator_bound: bool = False
    anomaly: str = ""
    raw: dict[str, str] = field(default_factory=dict)


@dataclass
class UsageSummary:
    international_up_mb: float = 0.0
    international_down_mb: float = 0.0
    domestic_up_mb: float = 0.0
    domestic_down_mb: float = 0.0


@dataclass
class UsageReport:
    start: str
    end: str
    total: int
    summary: UsageSummary
    rows: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False


def default_session_path() -> Path:
    """自助服务会话缓存放哪：Windows 本地 AppData，POSIX 用 XDG state。"""
    override = os.environ.get(ENV_SESSION_FILE)
    if override:
        return Path(override)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        root = Path(base) if base else Path.home()
        return root / "campus-auth" / "self-session.json"
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "campus-auth" / "self-session.json"


class SessionStore:
    """只缓存自助服务的 Cookie，不缓存密码。

    文件是 0600；`--no-session` 可以完全关掉。每次复用前先请求 dashboard，
    服务端说没登录就删掉缓存再走验证码。
    """

    def __init__(self, path: str | Path | None = None, *, ttl: float = 1800.0) -> None:
        self.path = Path(path) if path else default_session_path()
        self.ttl = ttl

    def _load(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def restore(self, base_url: str, account: str, transport: object) -> bool:
        data = self._load()
        if not data:
            return False
        if str(data.get("base_url") or "").rstrip("/") != base_url.rstrip("/"):
            return False
        if str(data.get("account") or "") != account:
            return False
        try:
            saved_at = float(data.get("saved_at") or 0)
        except (TypeError, ValueError):
            return False
        if not saved_at or time.time() - saved_at > self.ttl:
            return False
        jar = getattr(transport, "cookies", None)
        if not isinstance(jar, CookieJar):
            return False
        host = urllib.parse.urlsplit(base_url).hostname or ""
        loaded = 0
        for item in data.get("cookies") or []:
            if not isinstance(item, dict):
                continue
            domain = str(item.get("domain") or host)
            if domain.lstrip(".") != host and not host.endswith("." + domain.lstrip(".")):
                continue
            expires = item.get("expires")
            try:
                expires_at = float(expires) if expires is not None else None
            except (TypeError, ValueError):
                expires_at = None
            if expires_at is not None and expires_at < time.time():
                continue
            try:
                jar.set_cookie(
                    Cookie(
                        version=0,
                        name=str(item["name"]),
                        value=str(item["value"]),
                        port=None,
                        port_specified=False,
                        domain=domain,
                        domain_specified=bool(item.get("domain_specified")),
                        domain_initial_dot=bool(item.get("domain_initial_dot")),
                        path=str(item.get("path") or "/"),
                        path_specified=True,
                        secure=bool(item.get("secure")),
                        expires=int(expires_at) if expires_at is not None else None,
                        discard=False,
                        comment=None,
                        comment_url=None,
                        rest={},
                        rfc2109=False,
                    )
                )
                loaded += 1
            except (KeyError, TypeError, ValueError):
                continue
        return loaded > 0

    def save(self, base_url: str, account: str, transport: object) -> bool:
        jar = getattr(transport, "cookies", None)
        if not isinstance(jar, CookieJar):
            return False
        cookies = [
            {
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "domain_specified": cookie.domain_specified,
                "domain_initial_dot": cookie.domain_initial_dot,
                "path": cookie.path,
                "secure": cookie.secure,
                "expires": cookie.expires,
            }
            for cookie in jar
        ]
        if not cookies:
            return False
        payload = {
            "base_url": base_url.rstrip("/"),
            "account": account,
            "saved_at": time.time(),
            "cookies": cookies,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name + ".tmp")
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(temporary, self.path)
            if os.name != "nt":
                self.path.chmod(0o600)
        except OSError:
            return False
        return True

    def clear(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()


def _pick(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return ""


def _text(fragment: str) -> str:
    fragment = re.sub(r"<[^>]+>", " ", fragment or "")
    return re.sub(r"\s+", " ", html_module.unescape(fragment)).strip()


def _label(value: str) -> str:
    return re.sub(r"[\s\u00a0\u3000]+", "", value or "").rstrip(":：")


def _dedupe(value: str) -> str:
    """门户偶尔把“正常 正常”拼在一起；只去这种整段重复。"""
    words = value.split()
    if len(words) >= 2 and len(words) % 2 == 0:
        half = len(words) // 2
        if words[:half] == words[half:]:
            return " ".join(words[:half])
    return value


def _input_value(html: str, name: str) -> str:
    for pattern in (
        rf'name=["\']{re.escape(name)}["\'][^>]*value=["\']([^"\']*)["\']',
        rf'value=["\']([^"\']*)["\'][^>]*name=["\']{re.escape(name)}["\']',
    ):
        match = re.search(pattern, html, re.I | re.S)
        if match:
            return html_module.unescape(match.group(1)).strip()
    return ""


def parse_login_page(html: str) -> LoginPage:
    action = re.search(r"<form\b[^>]*\baction=[\"']([^\"']+)[\"']", html, re.I | re.S)
    checkcode = _input_value(html, "checkcode")
    block = re.search(r"<div\b[^>]*\bid=[\"']randomDiv[\"'][^>]*>", html, re.I)
    captcha_required = bool(
        block
        and "hide" not in (re.search(r"class=[\"']([^\"']*)[\"']", block.group(0), re.I) or [""])[0]
    )
    return LoginPage(
        action=html_module.unescape(action.group(1)).strip() if action else "login/verify",
        checkcode=checkcode,
        captcha_required=captcha_required,
    )


def parse_login_error(html: str) -> str:
    for pattern in (
        r"\}\)\('([^']*)'\)",
        r"alert\('([^']*)'\)",
        r"showError\(['\"]([^'\"]*)['\"]\)",
    ):
        match = re.search(pattern, html, re.S)
        if match:
            return html_module.unescape(match.group(1)).strip()
    match = re.search(r"(账号或密码[^<\n]{0,30})", html)
    return match.group(1).strip() if match else ""


def parse_dashboard(html: str) -> dict[str, str]:
    """把 dashboard 的 dt/dd 与 label/value 两套写法收成 map。"""
    clean = re.sub(r"<script\b[\s\S]*?</script>", " ", html, flags=re.I)
    clean = re.sub(r"<style\b[\s\S]*?</style>", " ", clean, flags=re.I)
    fields: dict[str, str] = {}
    for value, label in re.findall(
        r"<dt\b[^>]*>(.*?)</dt>\s*<dd\b[^>]*>(.*?)</dd>", clean, re.I | re.S
    ):
        key, val = _label(_text(label)), _text(value)
        if key and val and key not in fields:
            fields[key] = _dedupe(val)
    for label, _tag, value in re.findall(
        r"<label\b(?![^>]*\bfor=)[^>]*>(.*?)</label>(?:\s*</div>)?\s*<(div|span|p|td)\b[^>]*>(.*?)</\2>",
        clean,
        re.I | re.S,
    ):
        key, val = _label(_text(label)), _text(value)
        if key and val and key not in fields:
            fields[key] = _dedupe(val)
    return fields


def _is_login_page(html: str) -> bool:
    return "login/verify" in html and 'name="checkcode"' in html


def _summary_number(summary: dict[str, Any], key: str) -> float:
    value = summary.get(key)
    if value is None or value == "":
        return 0.0
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def normalize_usage_row(row: dict[str, Any]) -> dict[str, str]:
    """把门户的上网记录行压成 CLI 稳定字段；原始行仍留在 JSON 的 rows 里。"""
    return {
        "login_time": _pick(row, "loginTime", "login_time", "onlineTime", "startTime"),
        "logout_time": _pick(row, "logoutTime", "logout_time", "offlineTime", "endTime"),
        "ip": _pick(row, "ip", "onlineIp", "userIp", "framedIp"),
        "mac": _pick(row, "mac", "userMac").upper().replace(":", "").replace("-", ""),
        "up_mb": _pick(row, "upFlow", "upflow", "up_mb", "upMB"),
        "down_mb": _pick(row, "downFlow", "downflow", "down_mb", "downMB"),
        "duration": _pick(row, "useTime", "timeLong", "duration"),
        "terminal_type": _pick(row, "terminalType", "terminal_type").lstrip("#").strip(),
    }


class SelfServiceClient:
    def __init__(
        self,
        base_url: str,
        *,
        transport: Transport | None = None,
        timeout: float = 20.0,
        verify_tls: bool = False,
        session: SessionStore | None = None,
    ) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ConfigError(f"自助服务地址必须以 http(s):// 开头: {base_url!r}")
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout = timeout
        self.transport = transport or UrllibTransport(verify_tls=verify_tls)
        self.session = session

    # ---------- 基础请求 ----------

    def _url(self, path: str) -> str:
        return urllib.parse.urljoin(self.base_url, path.lstrip("/"))

    def _get(self, path: str, **params: object) -> Response:
        url = self._url(path)
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return self.transport.send(
            url, timeout=self.timeout, limit=SELF_MAX_BODY, allow_redirects=True
        )

    def _post(self, action: str, form: dict[str, str]) -> Response:
        if action.startswith(("http://", "https://")):
            url = action
        elif action.startswith("/"):
            parts = urllib.parse.urlsplit(self.base_url)
            url = f"{parts.scheme}://{parts.netloc}{action}"
        elif action.startswith("login/"):
            url = urllib.parse.urljoin(self.base_url, action)
        else:
            url = urllib.parse.urljoin(self.base_url + "login/", action)
        return self.transport.send(
            url,
            data=urllib.parse.urlencode(form).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=self.timeout,
            limit=SELF_MAX_BODY,
            allow_redirects=True,
        )

    # ---------- 登录 ----------

    def login_page(self) -> LoginPage:
        response = self._get("login/")
        if response.status >= 400:
            raise SelfServiceError(f"自助服务登录页返回 HTTP {response.status}")
        return parse_login_page(response.text)

    def captcha(self) -> bytes:
        response = self._get("login/randomCode", t=int(time.time() * 1000))
        if response.status >= 400 or not response.body:
            raise SelfServiceError("取不到验证码图片")
        return response.body

    def _post_login(self, page: LoginPage, account: str, password: str, code: str) -> Response:
        return self._post(
            page.action,
            {
                "foo": "",
                "bar": "",
                "checkcode": page.checkcode,
                "code": code,
                "account": account,
                "password": hashlib.md5(password.encode("utf-8")).hexdigest(),
                "submit": "",
            },
        )

    @staticmethod
    def _logged_in(response: Response) -> bool:
        if "/dashboard" in (response.url or "").lower():
            return True
        if _is_login_page(response.text):
            return False
        return response.status == 200 and (
            "账户余额" in response.text
            or "已用时长" in response.text
            or 'id="dashboard"' in response.text
        )

    def login(
        self,
        account: str,
        password: str,
        *,
        captcha: str | None = None,
        on_captcha: Callable[[bytes, str], str] | None = None,
        use_session: bool = True,
    ) -> None:
        """登录自助服务。

        第一次先不带验证码试：有的部署不要求，有的只有失败几次才要。服务端说
        “验证码错误”时再取图，交给 `on_captcha` 问一次；脚本可以直接传 `captcha`。
        """
        if (
            use_session
            and self.session
            and self.session.restore(self.base_url, account, self.transport)
        ):
            if self._session_alive():
                self.session.save(self.base_url, account, self.transport)
                return
            self.session.clear()

        page = self.login_page()
        code = captcha or ""
        response = self._post_login(page, account, password, code)
        if self._logged_in(response):
            self._remember(account, use_session)
            return

        message = parse_login_error(response.text) or "账号或密码错误"
        if "验证码" not in message:
            raise SelfServiceAuthError(message)

        if captcha is None and on_captcha is not None:
            image = self.captcha()
            code = on_captcha(image, message).strip()
            if code:
                page = parse_login_page(response.text)
                if not page.checkcode:
                    page = self.login_page()
                response = self._post_login(page, account, password, code)
                if self._logged_in(response):
                    self._remember(account, use_session)
                    return
                message = parse_login_error(response.text) or message

        # 再取一张：可能是刚才那张输错了，也可能是服务端换了 session
        try:
            image = self.captcha()
        except SelfServiceError:
            image = b""
        raise CaptchaRequired(image, message)

    def _session_alive(self) -> bool:
        """缓存 Cookie 还能不能进 dashboard；网络错误照旧往上抛。"""
        response = self._get("dashboard")
        return response.status == 200 and not _is_login_page(response.text)

    def _remember(self, account: str, use_session: bool) -> None:
        if use_session and self.session:
            self.session.save(self.base_url, account, self.transport)

    # ---------- 数据 ----------

    def _ensure_logged_in(self, response: Response) -> None:
        if _is_login_page(response.text):
            raise SelfServiceAuthError("自助服务登录已过期，请重新运行")

    def info(self) -> AccountInfo:
        response = self._get("dashboard")
        self._ensure_logged_in(response)
        fields = parse_dashboard(response.text)
        info = AccountInfo(
            account=fields.get("账号", ""),
            name=fields.get("用户名称") or fields.get("姓名") or fields.get("用户名", ""),
            status=fields.get("状态", ""),
            plan=fields.get("套餐", "") or fields.get("套餐名称", ""),
            billing=fields.get("计费方式", ""),
            balance=fields.get("账户余额", "") or fields.get("余额", ""),
            used_time=fields.get("已用时长", ""),
            available_time=fields.get("可用时长", "") or fields.get("剩余时长", ""),
            raw=fields,
        )
        try:
            operator = self._get("service/operatorId")
            self._ensure_logged_in(operator)
            telecom = _input_value(operator.text, "FLDEXTRA1")
            cmcc = _input_value(operator.text, "FLDEXTRA3")
            password_set = bool(_input_value(operator.text, "FLDEXTRA4"))
            info.operator_account = telecom or cmcc
            info.operator_bound = bool(info.operator_account or password_set)
        except CampusAuthError:
            pass
        try:
            person = self._get("setting/personList")
            self._ensure_logged_in(person)
            anomaly = _input_value(person.text, "userCompany")
            info.anomaly = "" if anomaly in {"", "N/A", "n/a"} else anomaly
        except CampusAuthError:
            pass
        if not any((info.status, info.plan, info.balance, info.used_time, info.available_time)):
            raise SelfServiceError("自助服务首页结构变了：没解析出状态/套餐/时长")
        return info

    def devices(self) -> list[Device]:
        response = self._get("dashboard/getOnlineList", t=int(time.time() * 1000))
        self._ensure_logged_in(response)
        try:
            payload = json.loads(response.text)
        except json.JSONDecodeError as exc:
            raise ParseError(f"在线终端不是 JSON: {response.text[:120]!r}") from exc
        if isinstance(payload, dict):
            rows = payload.get("rows") or payload.get("list") or payload.get("data") or []
        else:
            rows = payload
        if not isinstance(rows, list):
            raise ParseError("在线终端返回的不是数组")
        devices: list[Device] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            device = Device(
                session_id=_pick(row, "sessionId", "sessionid", "id"),
                ip=_pick(row, "ip", "onlineIp", "userIp"),
                mac=_pick(row, "mac", "userMac").upper().replace(":", "").replace("-", ""),
                login_time=_pick(row, "loginTime", "login_time", "onlineTime"),
                use_time=_pick(row, "useTime", "use_time", "timeLong"),
                up_flow=_pick(row, "upFlow", "upflow", "up_flow"),
                down_flow=_pick(row, "downFlow", "downflow", "down_flow"),
                terminal_type=_pick(row, "terminalType", "terminal_type").lstrip("#").strip(),
            )
            if device.session_id or device.ip:
                devices.append(device)
        return devices

    def kick(self, session_id: str) -> tuple[bool, str]:
        response = self._get("dashboard/tooffline", sessionid=session_id, t=int(time.time() * 1000))
        self._ensure_logged_in(response)
        try:
            payload = json.loads(response.text)
        except json.JSONDecodeError:
            ok = "success" in response.text.lower() and "false" not in response.text.lower()
            return ok, _text(response.text)[:120]
        if not isinstance(payload, dict):
            return False, str(payload)[:120]
        ok = (
            payload.get("success") is True
            or payload.get("result") in (1, "1", True, "success", "ok")
            or str(payload.get("error") or "").lower() == "ok"
        )
        message = str(payload.get("msg") or payload.get("message") or payload.get("error") or "")
        return ok, message

    def usage(
        self,
        start: str,
        end: str,
        *,
        page_size: int = 200,
        max_pages: int = 10,
    ) -> UsageReport:
        rows: list[dict[str, Any]] = []
        summary: dict[str, Any] = {}
        total = 0
        for page in range(1, max_pages + 1):
            response = self._get(
                "bill/getUserOnlineLog",
                pageSize=page_size,
                pageNumber=page,
                sortName="loginTime",
                sortOrder="DESC",
                startTime=start,
                endTime=end,
            )
            self._ensure_logged_in(response)
            try:
                payload = json.loads(response.text)
            except json.JSONDecodeError as exc:
                raise ParseError(f"上网记录不是 JSON: {response.text[:120]!r}") from exc
            if not isinstance(payload, dict):
                raise ParseError("上网记录返回的不是对象")
            summary = (
                payload.get("summary") if isinstance(payload.get("summary"), dict) else summary
            )
            page_rows = payload.get("rows") or []
            if not isinstance(page_rows, list):
                raise ParseError("上网记录的 rows 不是数组")
            rows.extend(row for row in page_rows if isinstance(row, dict))
            try:
                total = int(payload.get("total") or 0)
            except (TypeError, ValueError):
                total = len(rows)
            if not page_rows or len(rows) >= total:
                break
        return UsageReport(
            start=start,
            end=end,
            total=max(total, len(rows)),
            summary=UsageSummary(
                international_up_mb=_summary_number(summary, "INTERNETUPFLOW"),
                international_down_mb=_summary_number(summary, "INTERNETDOWNFLOW"),
                domestic_up_mb=_summary_number(summary, "CHINANETUPFLOW"),
                domestic_down_mb=_summary_number(summary, "CHINANETDOWNFLOW"),
            ),
            rows=rows,
            truncated=len(rows) < total,
        )


__all__ = [
    "AccountInfo",
    "CaptchaRequired",
    "Device",
    "LoginPage",
    "SelfServiceAuthError",
    "SelfServiceClient",
    "SelfServiceError",
    "UsageReport",
    "UsageSummary",
    "normalize_usage_row",
    "parse_dashboard",
    "parse_login_error",
    "parse_login_page",
]
