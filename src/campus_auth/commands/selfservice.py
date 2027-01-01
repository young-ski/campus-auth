"""自助服务命令：先只做 devices，info/usage 随后按同一套客户端接上。"""

from __future__ import annotations

import argparse
import csv
import io
import os
import subprocess
import sys
import tempfile
import urllib.parse
from datetime import date, datetime
from pathlib import Path

from .. import net
from ..adapters import get_adapter
from ..config import Config
from ..errors import EXIT_OK, EXIT_REJECTED, CampusAuthError, ConfigError
from ..selfservice import (
    CaptchaRequired,
    Device,
    SelfServiceClient,
    SelfServiceError,
    SessionStore,
    UsageReport,
    normalize_usage_row,
)
from ._common import _config, _dump, _err, _note, _restrict, _say
from ._prompt import can_prompt as _can_prompt
from ._prompt import commit as _commit
from ._prompt import fill as _fill


def _client(args: argparse.Namespace) -> tuple[Config, SelfServiceClient]:
    config = _config(args)
    asked = _fill(config, args, need_password=True)
    args._asked = asked
    if asked:
        _say("")
    config.validate(need_password=True, need_account=True)
    adapter = get_adapter(config.adapter)
    base_url = (config.self_url or adapter.self_url).strip()
    if not base_url:
        raise ConfigError(
            f"适配层 {adapter.name} 没有自助服务地址：用 --self-url http://<IP>:8080/Self/ 指定"
        )
    session = None
    if not getattr(args, "no_session", False):
        ttl = float(getattr(args, "session_ttl", 1800.0))
        if ttl <= 0:
            raise ConfigError("--session-ttl 必须大于 0；不想缓存就用 --no-session")
        session = SessionStore(getattr(args, "session_file", None), ttl=ttl)
    return config, SelfServiceClient(
        base_url,
        timeout=config.timeout,
        verify_tls=config.verify_tls,
        session=session,
    )


def _captcha_file(args: argparse.Namespace) -> Path:
    if getattr(args, "captcha_image", None):
        return Path(args.captcha_image)
    return Path(tempfile.gettempdir()) / "campus-auth-captcha.png"


def open_image(path: Path) -> bool:
    """用系统默认查看器打开图片；失败只返回 False，别让验证码流程崩掉。"""
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(
                ["open", str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(
                ["xdg-open", str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except (OSError, AttributeError):
        return False
    return True


def _ask_captcha(args: argparse.Namespace):
    """把图片落盘、提示输入；非交互环境直接要求 --captcha。"""

    def ask(image: bytes, message: str) -> str:
        path = _captcha_file(args)
        try:
            path.write_bytes(image)
            _restrict(path)
            args._captcha_saved = str(path)
        except OSError as exc:
            raise ConfigError(f"写不了验证码图片 {path}: {exc}") from exc
        _err(f"! {message}")
        _err(f"验证码图片: {path}")
        if not _can_prompt(args):
            raise CaptchaRequired(image, f"{message}；非交互环境请用 --captcha 传入 4 位数字")
        if not getattr(args, "no_open_captcha", False) and not open_image(path):
            _err("（自动打开失败，请手动打开上面的图片）")
        _err("验证码（4 位数字）: ")
        code = sys.stdin.readline().strip()
        if not code:
            raise CaptchaRequired(image, message)
        return code

    return ask


def _login(args: argparse.Namespace, config: Config, client: SelfServiceClient) -> None:
    if getattr(args, "captcha", None):
        client.login(
            config.account,
            config.password,
            captcha=args.captcha,
            use_session=not getattr(args, "no_session", False),
        )
    else:
        client.login(
            config.account,
            config.password,
            on_captcha=_ask_captcha(args),
            use_session=not getattr(args, "no_session", False),
        )
    _remember_once(args, config)


def _remember_once(args: argparse.Namespace, config: Config) -> None:
    """第一次问到的账号/密码，登录成功之后再落盘 —— 打错的密码不该被记住。"""
    asked = getattr(args, "_asked", "")
    if not asked or getattr(args, "_remembered", False):
        return
    secret = config.password if "password" in asked else ""
    _say(f"· {_commit(config, args, secret=secret)}")
    args._remembered = True


def _fail(args: argparse.Namespace, exc: CampusAuthError) -> int:
    if isinstance(exc, CaptchaRequired) and exc.image and not getattr(args, "_captcha_saved", ""):
        path = _captcha_file(args)
        try:
            path.write_bytes(exc.image)
            _restrict(path)
            _err(f"验证码图片: {path}")
            if not getattr(args, "no_open_captcha", False) and _can_prompt(args):
                open_image(path)
        except OSError:
            pass
    _err(f"! {exc}")
    if getattr(args, "json", False):
        _dump({"ok": False, "error": str(exc)})
    return exc.exit_code


def _local_ip(config: Config, base_url: str) -> str:
    if config.ip:
        return config.ip
    parts = urllib.parse.urlsplit(base_url)
    try:
        return net.local_ip(parts.hostname or "", parts.port or 80)
    except Exception:
        return ""


def _local_mac(config: Config, ip: str) -> str:
    value = config.mac or net.local_mac(ip or None) or ""
    return value.upper().replace(":", "").replace("-", "")


def _mark_current(devices: list[Device], config: Config, base_url: str) -> str:
    ip = _local_ip(config, base_url)
    mac = _local_mac(config, ip)
    for device in devices:
        device.current = bool(ip and device.ip == ip) or bool(mac and device.mac == mac)
    return ip


def _table(devices: list[Device]) -> str:
    rows = [
        ("#", "IP", "MAC", "登录时间", "已用", "上行/下行", "终端", "本机", "会话ID"),
        *[
            (
                index,
                device.ip or "?",
                device.mac or "?",
                device.login_time or "?",
                device.use_time or "?",
                f"{device.up_flow or '?'}/{device.down_flow or '?'}",
                device.terminal_type or "?",
                "*" if device.current else "",
                device.session_id or "?",
            )
            for index, device in enumerate(devices, 1)
        ],
    ]
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    lines: list[str] = []
    for index, row in enumerate(rows):
        lines.append("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
        if index == 0:
            lines.append("  ".join("-" * width for width in widths))
    return "\n".join(lines)


def _kick_targets(args: argparse.Namespace, devices: list[Device], current_ip: str) -> list[Device]:
    if args.kick and args.kick_others:
        raise ConfigError("`--kick` 和 `--kick-others` 只能给一个")
    if args.kick:
        for device in devices:
            if device.session_id == args.kick:
                return [device]
        raise SelfServiceError(f"在线列表里没有会话 {args.kick}")
    if not args.kick_others:
        return []
    if not current_ip:
        raise ConfigError("认不出本机 IP，不敢 `--kick-others`；用 --ip 指定本机 IP 再试")
    targets = [device for device in devices if not device.current]
    if devices and not any(device.current for device in devices):
        raise SelfServiceError(
            "在线列表里没有本机会话，`--kick-others` 会误伤；先确认 IP 或改用 `--kick <会话ID>`"
        )
    return targets


def cmd_devices(args: argparse.Namespace) -> int:
    try:
        config, client = _client(args)
        _login(args, config, client)
        devices = client.devices()
    except CampusAuthError as exc:
        return _fail(args, exc)

    current_ip = _mark_current(devices, config, client.base_url)
    try:
        targets = _kick_targets(args, devices, current_ip)
    except CampusAuthError as exc:
        return _fail(args, exc)

    actions: list[dict[str, object]] = []
    if targets and not args.dry_run:
        for device in targets:
            ok, message = client.kick(device.session_id)
            actions.append(
                {
                    "session_id": device.session_id,
                    "ip": device.ip,
                    "ok": ok,
                    "msg": message,
                }
            )

    ok = all(bool(action["ok"]) for action in actions)
    if args.json:
        _dump(
            {
                "ok": ok,
                "account": config.account,
                "ip": current_ip,
                "count": len(devices),
                "sessions": [
                    {
                        "session_id": device.session_id,
                        "ip": device.ip,
                        "mac": device.mac,
                        "login_time": device.login_time,
                        "use_time": device.use_time,
                        "up_flow": device.up_flow,
                        "down_flow": device.down_flow,
                        "terminal_type": device.terminal_type,
                        "current": device.current,
                    }
                    for device in devices
                ],
                "kicked": actions,
                "dry_run": bool(args.dry_run),
            }
        )
    else:
        if devices:
            _say(_table(devices))
        else:
            _say("自助服务里没有在线终端。")
        if args.kick or args.kick_others:
            if args.dry_run:
                _say("")
                _say("将下线: " + "、".join(device.session_id for device in targets))
            elif actions:
                _say("")
                for action in actions:
                    mark = "✓" if action["ok"] else "✗"
                    _say(f"{mark} {action['session_id']} {action['msg'] or ''}".rstrip())
            else:
                _say("没有需要下线的终端。")

    if not ok:
        _note(args, "! 有会话没踢成功，稍后重试或到网页端操作。")
        return EXIT_REJECTED
    return EXIT_OK


def cmd_info(args: argparse.Namespace) -> int:
    try:
        config, client = _client(args)
        _login(args, config, client)
        info = client.info()
    except CampusAuthError as exc:
        return _fail(args, exc)

    if args.json:
        _dump(
            {
                "ok": True,
                "account": info.account or config.account,
                "name": info.name,
                "status": info.status,
                "plan": info.plan,
                "billing": info.billing,
                "balance": info.balance,
                "used_time": info.used_time,
                "available_time": info.available_time,
                "operator_account": info.operator_account,
                "operator_bound": info.operator_bound,
                "anomaly": info.anomaly,
                "fields": info.raw,
            }
        )
        return EXIT_OK

    rows = [
        ("账号", info.account or config.account),
        ("姓名", info.name),
        ("状态", info.status),
        ("套餐", info.plan),
        ("计费方式", info.billing),
        ("账户余额", info.balance),
        ("已用时长", info.used_time),
        ("可用时长", info.available_time),
        ("运营商绑定", info.operator_account or ("已绑定" if info.operator_bound else "")),
        ("异常信息", info.anomaly),
    ]
    for label, value in rows:
        _say(f"{label}: {value or '(门户未回)'}")
    return EXIT_OK


def _day(value: str | None, default: date) -> date:
    if not value:
        return default
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ConfigError(f"日期要写成 YYYY-MM-DD: {value!r}") from exc


def _usage_rows(report: UsageReport) -> list[dict[str, str]]:
    return [normalize_usage_row(row) for row in report.rows]


def _usage_table(rows: list[dict[str, str]]) -> str:
    header = ("上线时间", "下线时间", "IP", "MAC", "上行MB", "下行MB", "时长", "终端")
    data = [
        (
            row["login_time"] or "?",
            row["logout_time"] or "-",
            row["ip"] or "?",
            row["mac"] or "?",
            row["up_mb"] or "?",
            row["down_mb"] or "?",
            row["duration"] or "?",
            row["terminal_type"] or "?",
        )
        for row in rows
    ]
    widths = [max(len(str(row[i])) for row in [header, *data]) for i in range(len(header))]
    lines: list[str] = []
    for index, row in enumerate([header, *data]):
        lines.append("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
        if index == 0:
            lines.append("  ".join("-" * width for width in widths))
    return "\n".join(lines)


def _usage_csv(rows: list[dict[str, str]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(("上线时间", "下线时间", "IP", "MAC", "上行MB", "下行MB", "时长", "终端"))
    for row in rows:
        writer.writerow(
            (
                row["login_time"],
                row["logout_time"],
                row["ip"],
                row["mac"],
                row["up_mb"],
                row["down_mb"],
                row["duration"],
                row["terminal_type"],
            )
        )
    return buffer.getvalue()


def _write_usage_csv(path: str, rows: list[dict[str, str]]) -> None:
    text = _usage_csv(rows)
    if path == "-":
        sys.stdout.write(text)
        sys.stdout.flush()
        return
    target = Path(path)
    try:
        target.write_text(text, encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise ConfigError(f"写不了 CSV {target}: {exc}") from exc
    _restrict(target)
    _err(f"CSV 已写到 {target}（{len(rows)} 行）")


def _usage_summary(report: UsageReport) -> str:
    summary = report.summary
    return (
        f"{report.start} ~ {report.end}  共 {report.total} 条\n"
        f"国内 上行 {summary.domestic_up_mb:.1f} MB / 下行 {summary.domestic_down_mb:.1f} MB   "
        f"国际 上行 {summary.international_up_mb:.1f} MB / "
        f"下行 {summary.international_down_mb:.1f} MB"
    )


def cmd_usage(args: argparse.Namespace) -> int:
    today = date.today()
    try:
        start = _day(args.start, today.replace(day=1))
        end = _day(args.end, today)
        if start > end:
            raise ConfigError("开始日期不能晚于结束日期")
        if (end - start).days > 366:
            raise ConfigError("日期范围不能超过一年")
        if args.page_size < 1 or args.max_pages < 1:
            raise ConfigError("--page-size 和 --max-pages 都要大于 0")
        if args.export == "-" and args.json:
            raise ConfigError("`-e -` 和 `--json` 都占 stdout，二选一")
    except ConfigError as exc:
        return _fail(args, exc)

    try:
        config, client = _client(args)
        _login(args, config, client)
        report = client.usage(
            start.isoformat(),
            end.isoformat(),
            page_size=args.page_size,
            max_pages=args.max_pages,
        )
    except CampusAuthError as exc:
        return _fail(args, exc)

    rows = _usage_rows(report)
    if args.export:
        try:
            _write_usage_csv(args.export, rows)
        except ConfigError as exc:
            return _fail(args, exc)

    if args.json:
        _dump(
            {
                "ok": True,
                "from": report.start,
                "to": report.end,
                "total": report.total,
                "returned": len(rows),
                "truncated": report.truncated,
                "summary": {
                    "international_up_mb": report.summary.international_up_mb,
                    "international_down_mb": report.summary.international_down_mb,
                    "domestic_up_mb": report.summary.domestic_up_mb,
                    "domestic_down_mb": report.summary.domestic_down_mb,
                },
                "rows": rows,
            }
        )
        return EXIT_OK

    if args.export != "-":
        _say(_usage_summary(report))
        _say("")
        if rows:
            _say(_usage_table(rows))
        else:
            _say("这段时间没有上网记录。")
    if report.truncated:
        _note(args, f"! 只取了前 {len(rows)} 条（门户共 {report.total} 条），加大 --max-pages 再查")
    return EXIT_OK
