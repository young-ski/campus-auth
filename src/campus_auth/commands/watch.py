"""保活循环。"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from ..keepalive import Cycle, watch
from ..logfile import RotatingLog, Tee
from ..runner import build
from ._common import _config, _dump, _say
from ._prompt import commit as _commit
from ._prompt import fill as _fill


def _startup_summary(config, ctx, interval: float, log_path: str | None) -> None:
    """跑之前把干的活说清楚：出了问题日志里得能对上号。"""
    _say(f"适配层 {ctx.adapter.name}  门户 {ctx.portal.base_url}")
    _say(f"账号 {config.account}  运营商 {config.operator}  IP {ctx.ip}  MAC {ctx.mac or '(空)'}")
    _say(f"间隔 {interval:g}s（±{config.jitter:.0%}）  单次超时 {config.timeout:g}s")
    if log_path:
        _say(f"日志 {log_path}")
    _say("Ctrl-C 停止；长期跑用 `campus-auth install` 装成登录自启")


def cmd_watch(args: argparse.Namespace) -> int:
    config = _config(args)
    asked = _fill(config, args)
    args._asked = asked
    if asked:
        _say("")
    ctx_stub = build(config)  # 提前校验配置，失败就别进循环了

    log = None
    if args.log:
        log = RotatingLog(Path(args.log))
        # pythonw 下 sys.stdout / stderr 是 None：让日志顶上，Tee 自己会去重
        sys.stdout = Tee(sys.stdout or log, log)  # type: ignore[assignment]
        sys.stderr = Tee(sys.stderr or log, log)  # type: ignore[assignment]

    interval = args.interval if args.interval is not None else config.interval
    if args.json:
        _dump(
            {
                "event": "start",
                "adapter": ctx_stub.adapter.name,
                "portal": ctx_stub.portal.base_url,
                "account": config.account,
                "operator": config.operator,
                "ip": ctx_stub.ip,
                "interval": interval,
                "log": args.log,
            }
        )
    else:
        _startup_summary(config, ctx_stub, interval, args.log)

    def make():
        return build(config).portal

    def report(cycle: Cycle, index: int) -> None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        took = f"{cycle.elapsed:.1f}s"
        if args.json:
            _dump(
                {
                    "event": "cycle",
                    "t": stamp,
                    "cycle": index,
                    "online": cycle.online,
                    "attempted": cycle.attempted,
                    "ok": cycle.ok,
                    "msg": cycle.message,
                    "elapsed_ms": round(cycle.elapsed * 1000),
                }
            )
        else:
            _say(f"[{stamp}] #{index} {cycle.message}（{took}）")
        # 演示轮次里第一次确认在线，才把问到的账号/密码存下来
        if cycle.ok and getattr(args, "_asked", "") and not getattr(args, "_remembered", False):
            secret = config.password if "password" in args._asked else ""
            _say(f"· {_commit(config, args, secret=secret)}")
            args._remembered = True

    try:
        return watch(
            make,
            account=config.account,
            password=config.password,
            operator=config.operator,
            interval=interval,
            jitter=config.jitter,
            probe_host=config.probe_host,
            once=args.once,
            max_cycles=args.cycles,
            on_cycle=report,
        )
    finally:
        if log is not None:
            log.close()
