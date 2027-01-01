"""命令行入口：只有 parser、分之调度和退出码。

各子命令的实现都在 `commands/` 包里。
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import traceback

from . import __version__, adapters
from .commands import (
    _dump,
    _err,
    cmd_adapters,
    cmd_check,
    cmd_devices,
    cmd_doctor,
    cmd_info,
    cmd_init,
    cmd_install,
    cmd_login,
    cmd_logout,
    cmd_new_adapter,
    cmd_onlinelist,
    cmd_password,
    cmd_probe,
    cmd_setup,
    cmd_status,
    cmd_unbind,
    cmd_uninstall,
    cmd_urls,
    cmd_usage,
    cmd_watch,
    cmd_whoami,
)
from .errors import (
    EXIT_OK,
    CampusAuthError,
    ConfigError,
    EnvironmentError_,
)

__all__ = ["main"]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="campus-auth",
        description="Dr.COM / eportal 校园网门户认证客户端",
        epilog="适配层用 --adapter 选，内置: " + ", ".join(adapters.names()),
    )
    parser.add_argument("--version", action="version", version=f"campus-auth {__version__}")
    parser.add_argument(
        "--show-secrets", action="store_true", help="报错里的密码不打码（默认打码）"
    )
    # 参数分三档：每个命令只挂它真用得上的，别让 `probe --help` 里冒 --password-stdin
    # argparse 的子命令默认值会盖掉根参数，所以副本用 SUPPRESS：给过才落值
    secrets = argparse.ArgumentParser(add_help=False)
    secrets.add_argument(
        "--show-secrets",
        action="store_true",
        default=argparse.SUPPRESS,
        help="报错里的密码不打码（默认打码）",
    )

    essential = argparse.ArgumentParser(add_help=False)
    essential.add_argument("--config", metavar="路径", help="配置文件路径")
    essential.add_argument("-a", "--account", metavar="学号", help="学号，纯数字，不带 @ 后缀")
    essential.add_argument(
        "-p", "--password", metavar="密码", help="密码（会留在 shell 历史里，推荐 password 子命令）"
    )
    essential.add_argument("--password-stdin", action="store_true", help="从标准输入读密码")
    essential.add_argument("--json", action="store_true", help="输出 JSON，给脚本读")

    identity = argparse.ArgumentParser(add_help=False)
    identity.add_argument("--adapter", metavar="名", help="换适配层，或 module:attr")
    identity.add_argument("--url", metavar="地址", help="覆盖门户地址")
    identity.add_argument("--ip", metavar="IP", help="覆盖本机 IP（排障 / 离线生成 URL）")
    identity.add_argument("--mac", metavar="MAC", help="覆盖 MAC（12 位十六进制）")

    tuning = argparse.ArgumentParser(add_help=False)
    tuning.add_argument("--timeout", type=float, metavar="秒", help="单次请求超时")
    tuning.add_argument("--retries", type=int, metavar="次", help="传输重试次数")
    tuning.add_argument(
        "--verify-tls",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="校验证书（默认不校验；--no-verify-tls 覆盖配置里的 true）",
    )

    # 只带账号、不带密码的父参数（注销 / 解绑 / 状态 / 检查都不需要密码）
    accounting = argparse.ArgumentParser(add_help=False, parents=[secrets])
    accounting.add_argument("--config", metavar="路径", help="配置文件路径")
    accounting.add_argument("-a", "--account", metavar="学号", help="学号，纯数字，不带 @ 后缀")
    accounting.add_argument("--json", action="store_true", help="输出 JSON，给脚本读")

    # 什么身份参数都没有的命令
    minimal = argparse.ArgumentParser(add_help=False, parents=[secrets])
    minimal.add_argument("--config", metavar="路径", help="配置文件路径")
    minimal.add_argument("--json", action="store_true", help="输出 JSON，给脚本读")

    # 不实现 --json 的命令就用这两个：宁可 argparse 报错，也别静默吃 flag
    plain = argparse.ArgumentParser(add_help=False, parents=[secrets])
    plain.add_argument("--config", metavar="路径", help="配置文件路径")

    creds = argparse.ArgumentParser(add_help=False, parents=[secrets])
    creds.add_argument("--config", metavar="路径", help="配置文件路径")
    creds.add_argument("-a", "--account", metavar="学号", help="学号，纯数字，不带 @ 后缀")
    creds.add_argument("-p", "--password", metavar="密码", help="密码（会留在 shell 历史里）")
    creds.add_argument("--password-stdin", action="store_true", help="从标准输入读密码")

    auth_parents = [essential, identity, tuning, secrets]

    # 自助服务是另一套登录（表单 + 验证码），只挂它真用得上的参数
    selfservice = argparse.ArgumentParser(add_help=False, parents=[secrets])
    selfservice.add_argument("--config", metavar="路径", help="配置文件路径")
    selfservice.add_argument("-a", "--account", metavar="学号", help="学号，纯数字")
    selfservice.add_argument("-p", "--password", metavar="密码", help="密码")
    selfservice.add_argument("--password-stdin", action="store_true", help="从标准输入读密码")
    selfservice.add_argument("--adapter", metavar="名", help="换适配层")
    selfservice.add_argument("--self-url", metavar="地址", help="覆盖自助服务地址")
    selfservice.add_argument("--captcha", metavar="四位", help="验证码；不给就交互式询问")
    selfservice.add_argument("--captcha-image", metavar="路径", help="验证码图片保存到哪")
    selfservice.add_argument(
        "--no-open-captcha", action="store_true", help="不要自动打开验证码图片"
    )
    selfservice.add_argument("--no-session", action="store_true", help="不读写自助服务会话缓存")
    selfservice.add_argument(
        "--session-ttl",
        type=float,
        default=1800.0,
        metavar="秒",
        help="会话缓存有效期，默认 1800",
    )
    selfservice.add_argument("--session-file", metavar="路径", help="会话缓存文件路径")
    selfservice.add_argument("--timeout", type=float, metavar="秒", help="单次请求超时")
    selfservice.add_argument(
        "--verify-tls",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="校验证书（默认不校验）",
    )
    selfservice.add_argument("--json", action="store_true", help="输出 JSON，给脚本读")

    sub = parser.add_subparsers(dest="command", required=True, metavar="命令")

    init = sub.add_parser(
        "init",
        parents=[plain, identity],
        help="生成配置模板",
        description="写一份配置模板。填 account、存密码之后再跑 status 自检。",
    )
    init.add_argument("-o", "--output", metavar="路径", help="写到哪个文件")
    init.add_argument("-f", "--force", action="store_true", help="覆盖已有文件")
    init.set_defaults(func=cmd_init)

    setup = sub.add_parser(
        "setup",
        parents=[plain, identity],
        help="首次配置一条龙（写配置、存密码、当场验一次）",
        description="写给刚拿到文件的人：填学号、存密码、验一次、可选开机自启。",
    )
    setup.add_argument("-f", "--force", action="store_true", help="覆盖已有配置")
    setup.set_defaults(func=cmd_setup)

    sub.add_parser(
        "adapters",
        parents=[plain],
        help="列出内置适配层与验证状态",
        description="看内置了哪些学校。加自己学校时照 generic 复制一份。",
    ).set_defaults(func=cmd_adapters)

    login_p = sub.add_parser(
        "login",
        parents=auth_parents,
        help="登录",
        description="认证一次。宿舍网段要 -w cmcc / -w unicom，教学楼不加。",
    )
    login_p.add_argument(
        "-w", "--operator", metavar="运营商", help="宿舍才需要：cmcc / unicom / dx"
    )
    login_p.add_argument("--remember", action="store_true", help="成功后把密码存进系统钥匙串")
    login_p.set_defaults(func=cmd_login)

    sub.add_parser(
        "logout",
        parents=[essential, identity, tuning, secrets],
        help="注销当前账号",
        description="让门户断开这台机器的会话。",
    ).set_defaults(func=cmd_logout)

    sub.add_parser(
        "unbind",
        parents=[essential, identity, tuning, secrets],
        help="解除 IP / MAC 绑定",
        description="换设备或提示 IP 被绑时用。只解绑，不注销。",
    ).set_defaults(func=cmd_unbind)

    sub.add_parser(
        "status",
        parents=[accounting, identity, tuning],
        help="看会话，标出哪条是你的",
        description="列出本 IP 与门户里的会话。没填 account 会直接指出来。",
    ).set_defaults(func=cmd_status)

    sub.add_parser(
        "whoami",
        parents=[accounting, identity, tuning],
        help="看这台机器登录的是哪个账号",
        description="按本机 IP（门户回得出 MAC 时也核对）找会话，不用先填 account。",
    ).set_defaults(func=cmd_whoami)

    check = sub.add_parser(
        "check",
        parents=[accounting, identity, tuning],
        help="只判定在线，结果走退出码",
        description="给脚本和监控用：在线 0、不在线 1、环境问题 3、传输问题 4。",
    )
    check.add_argument("-q", "--quiet", action="store_true", help="不输出，只看退出码")
    check.set_defaults(func=cmd_check)

    sub.add_parser(
        "doctor",
        parents=[plain, identity, tuning],
        help="体检：把排障要的信息一次打全",
        description="打印版本、配置路径、适配层、连通性与探测结论；密码只报来源。",
    ).set_defaults(func=cmd_doctor)

    probe_p = sub.add_parser(
        "probe",
        parents=[minimal, identity, tuning],
        help="先认门户是不是 Dr.COM",
        description="只请求匿名接口，不要账号密码。必须从校园网内跑。",
    )
    probe_p.add_argument("--no-follow", action="store_true", help="不跟随劫持页给的跳转地址")
    probe_p.add_argument(
        "--no-discover",
        action="store_true",
        help="不给 --url 时别从劫持页找地址，直接用适配层默认值",
    )
    probe_p.set_defaults(func=cmd_probe)

    onlinelist_p = sub.add_parser(
        "onlinelist",
        aliases=["online-list"],
        parents=[minimal, identity, tuning],
        help="扫网段列出所有在线会话",
        description=(
            "门户一次只答一个 IP，这里按网段逐个查一遍：默认三个楼全扫，"
            "也可用 -jxl / -ssl / -sxl 只查一个楼，或 --range 指定。"
            "`-e` 导出 CSV；失败地址会降并发重试。"
        ),
    )
    onlinelist_p.add_argument(
        "-r",
        "--range",
        action="append",
        metavar="网段",
        help="CIDR / 10.1.2.* / 10.1.2.1-254，可重复；默认用适配层里的",
    )
    onlinelist_p.add_argument(
        "-jxl", dest="zones", action="append_const", const="jxl", help="教学楼（10.152）"
    )
    onlinelist_p.add_argument(
        "-ssl", dest="zones", action="append_const", const="ssl", help="宿舍楼（10.138）"
    )
    onlinelist_p.add_argument(
        "-sxl", dest="zones", action="append_const", const="sxl", help="实训楼（10.247）"
    )
    onlinelist_p.add_argument(
        "-e", "--export", metavar="路径", help="导出 CSV；`-` 写到 stdout（不能与 --json 同用）"
    )
    onlinelist_p.add_argument("--workers", type=int, default=64, metavar="并发", help="默认 64")
    onlinelist_p.add_argument(
        "--retry",
        type=int,
        default=1,
        metavar="轮数",
        help="失败地址降并发重试几轮，默认 1；0 关闭",
    )
    onlinelist_p.add_argument("-q", "--quiet", action="store_true", help="不打印进度")
    onlinelist_p.set_defaults(func=cmd_onlinelist)

    devices_p = sub.add_parser(
        "devices",
        aliases=["terminals"],
        parents=[selfservice],
        help="列出自助服务里的在线终端",
        description="登录 Dr.COM 自助服务，列出本账号全部在线终端；可用 --kick 下线指定会话。",
    )
    devices_p.add_argument("--kick", metavar="会话ID", help="强制下线指定会话")
    devices_p.add_argument("--kick-others", action="store_true", help="下线除本机外的全部终端")
    devices_p.add_argument("--dry-run", action="store_true", help="只显示会下线谁")
    devices_p.set_defaults(func=cmd_devices)

    info_p = sub.add_parser(
        "info",
        parents=[selfservice],
        help="看自助服务账号概览",
        description="登录 Dr.COM 自助服务，查看状态、套餐、余额、已用/可用时长和运营商绑定。",
    )
    info_p.set_defaults(func=cmd_info)

    usage_p = sub.add_parser(
        "usage",
        parents=[selfservice],
        help="查自助服务上网记录",
        description="按日期查自助服务的上网记录和国内/国际流量汇总；支持 CSV 和 --json。",
    )
    usage_p.add_argument("--from", dest="start", metavar="日期", help="YYYY-MM-DD，默认本月 1 日")
    usage_p.add_argument("--to", dest="end", metavar="日期", help="YYYY-MM-DD，默认今天")
    usage_p.add_argument(
        "--page-size", type=int, default=200, metavar="条数", help="每页条数，默认 200"
    )
    usage_p.add_argument(
        "--max-pages", type=int, default=10, metavar="页数", help="最多拉几页，默认 10"
    )
    usage_p.add_argument("-e", "--export", metavar="路径", help="导出 CSV；`-` 写到 stdout")
    usage_p.set_defaults(func=cmd_usage)

    new_adapter = sub.add_parser(
        "new-adapter",
        parents=[plain],
        help="按代号生成一个适配层骨架",
        description="生成带必改清单的骨架；默认写进 adapters/，目录不存在就写当前目录。",
    )
    new_adapter.add_argument("name", metavar="代号")
    new_adapter.add_argument("--dir", metavar="目录", help="写到哪个目录")
    new_adapter.add_argument("-f", "--force", action="store_true", help="覆盖已有文件")
    new_adapter.set_defaults(func=cmd_new_adapter)

    urls = sub.add_parser(
        "urls",
        parents=[creds, identity, tuning],
        help="为当前 IP 生成快捷方式",
        description="生成 .url / .desktop。里面的密码是可还原的密文，别随手分享。",
    )
    urls.add_argument("-o", "--output", metavar="目录", help="输出目录")
    urls.set_defaults(func=cmd_urls)

    watch_p = sub.add_parser(
        "watch",
        parents=auth_parents,
        help="断线自动重连",
        description="前台保活循环。长期跑用 install 装成登录自启。",
    )
    watch_p.add_argument(
        "-w", "--operator", metavar="运营商", help="宿舍才需要：cmcc / unicom / dx"
    )
    watch_p.add_argument("--once", action="store_true", help="只跑一轮")
    watch_p.add_argument("--cycles", type=int, metavar="轮数", help="跑多少轮后退出")
    watch_p.add_argument("--interval", type=float, metavar="秒", help="两轮间隔秒数")
    watch_p.add_argument(
        "--log", metavar="路径", help="同时写进这个文件（按 1 MiB 轮转，留一份 .1）"
    )
    watch_p.set_defaults(func=cmd_watch)

    password_p = sub.add_parser(
        "password",
        parents=[creds, identity],
        help="密码存进 / 删出系统钥匙串",
        description="交互式输入（不回显）；管道里则读一行。",
    )
    password_p.add_argument("--forget", action="store_true", help="删掉存着的密码")
    password_p.add_argument("--show", action="store_true", help="只看有没有存，不写入")
    password_p.set_defaults(func=cmd_password)

    install_p = sub.add_parser(
        "install",
        parents=[plain, identity],
        help="把 watch 装成登录自启",
        description="Windows 写 HKCU Run、Linux 写 systemd 用户单元、macOS 写 LaunchAgent。",
    )
    install_p.add_argument("--dry-run", action="store_true", help="只打印要写什么、跑什么")
    install_p.set_defaults(func=cmd_install)

    uninstall_p = sub.add_parser(
        "uninstall",
        parents=[plain, identity],
        help="卸掉 install 装的自启",
        description="停掉并删除 install 写下的东西。",
    )
    uninstall_p.add_argument("--dry-run", action="store_true", help="只打印要跑什么")
    uninstall_p.set_defaults(func=cmd_uninstall)
    return parser


def _force_utf8() -> None:
    """重定向到文件/管道时统一成 UTF-8；控制台保持它自己的编码。

    在 cp936 控制台上硬推 UTF-8 会被按 GBK 解码成"置信�?"，所以 tty 不动。
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is None or getattr(stream, "isatty", lambda: False)():
            continue
        with contextlib.suppress(AttributeError, ValueError, OSError):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    _force_utf8()
    args = _parser().parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, EnvironmentError_, CampusAuthError) as exc:
        # 人读的一律进 stderr；要 JSON 的话 stdout 上补一份机器可读的错误对象
        prefix = {
            ConfigError: "配置: ",
            EnvironmentError_: "环境: ",
        }.get(type(exc), "")
        _err(f"{prefix}{exc}")
        if getattr(args, "json", False):
            _dump({"ok": False, "error": str(exc)})
        return exc.exit_code
    except KeyboardInterrupt:
        _err("已中断")
        return 130
    except (BrokenPipeError, OSError) as exc:
        # `campus-auth ... | head` 会在这里断掉：POSIX 是 errno 32，Windows 管道是 22。
        # 22 在 Windows 上也可能真是写失败，分不开 —— 所以会写文件的命令自己 catch
        # OSError（`init` 就是这么做的），这里只兜住管道。
        if isinstance(exc, BrokenPipeError) or getattr(exc, "errno", None) in {22, 32}:
            with contextlib.suppress(OSError, ValueError):
                sys.stdout = open(os.devnull, "w")  # noqa: SIM115
            return EXIT_OK
        _err(f"意外错误: {exc!r}")
        traceback.print_exc()
        return 70
    except Exception as exc:  # 未预期的错误给 traceback，别静默
        _err(f"意外错误: {exc!r}")
        traceback.print_exc()
        return 70


if __name__ == "__main__":
    sys.exit(main())
