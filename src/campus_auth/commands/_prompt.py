"""缺账号/密码时，在终端里直接问。

三个原则：

1. **只在真终端里问**。管道、计划任务、`--json`、`--password-stdin` 一律不问 ——
   脚本最怕的就是命令卡在等输入。
2. **问了才存，验证过才存**。密码打错了不该被记进配置文件；由调用方在登录成功之后
   调 `commit()`。
3. **钥匙串优先**。存得进钥匙串就不写明文；进不去才写配置文件（和 `setup` 一致）。
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys

from .. import credentials
from ..adapters import get_adapter
from ..config import ENV_PASSWORD, Config, config_target, save_credentials
from ..errors import ConfigError
from ._common import CONFIG_TEMPLATE, _say

ACCOUNT = re.compile(r"\d+")


def can_prompt(args: argparse.Namespace) -> bool:
    """这次运行能不能停下来问人。"""
    if getattr(args, "json", False):
        return False  # --json 是给脚本的契约，不能卡住
    if getattr(args, "password_stdin", False):
        return False  # 已经声明从管道读
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):  # 没有 stdin（pythonw）
        return False


def _read(prompt: str) -> str | None:
    """读一行；EOF 返回 None，Ctrl-C 照旧往上抛（交给 cli 报「已中断」）。"""
    try:
        return input(prompt)
    except EOFError:
        _say("")
        return None


def ask_account(keep: str = "") -> str | None:
    """问学号。只认数字；手快把 `@cmcc` 抄进来的取前面那段。"""
    if keep:
        _say(f"沿用上次填的学号 {keep}（想换就加 --force 重来）。")
        return keep
    for attempt in range(3):
        raw = _read("学号（纯数字）: ")
        if raw is None:
            return None
        account = raw.strip()
        if "@" in account:
            account = account.split("@", 1)[0]
        if account and ACCOUNT.fullmatch(account):
            return account
        if attempt == 0:
            _say("! 学号只填数字。")
    _say("! 三次都没填对。")
    return None


def ask_password(account: str, *, allow_stdin: bool = False) -> str | None:
    """问密码。终端里不回显；`allow_stdin` 时非终端就读一行（给管道装用）。"""
    try:
        if allow_stdin and not sys.stdin.isatty():
            _say("（从标准输入读一行密码）")
            return sys.stdin.readline().rstrip("\r\n")
        return getpass.getpass(f"{account} 的密码（输入时不显示）: ")
    except EOFError:
        _say("")
        return None


def fill(config: Config, args: argparse.Namespace, *, need_password: bool = True) -> str:
    """把缺的账号/密码问出来，就地填进 `config`。

    返回 `"account"` / `"password"` / `"both"` / `""`（没问，或问到了但没变）。
    """
    if not can_prompt(args):
        return ""

    asked = []
    if not config.account:
        account = ask_account()
        if not account:
            raise ConfigError(
                "没读到学号，已取消。想一次配好跑 `campus-auth setup`；"
                "非交互环境用 -a 或写进配置文件。"
            )
        config.account = account
        asked.append("account")

    if need_password and not config.password:
        secret = ask_password(config.account)
        if not secret:
            raise ConfigError(
                "没读到密码，已取消。非交互环境用 -p / --password-stdin / `campus-auth password`。"
            )
        _check_ascii(secret)
        config.password = secret
        config.password_source = "手动输入"
        asked.append("password")

    return "+".join(asked)


def _check_ascii(secret: str) -> None:
    if not secret.isascii():
        _say("! 密码里有非 ASCII 字符：门户前端只按 ASCII 取 charCode，密文会和浏览器不一致。")


def commit(config: Config, args: argparse.Namespace, *, secret: str = "") -> str:
    """把账号（和密码，若这次新问了）落到磁盘。返回一句给用户看的结果。"""
    path = config_target(getattr(args, "config", None))
    template = CONFIG_TEMPLATE.format(
        env=ENV_PASSWORD,
        adapter=config.adapter,
        base_url=config.base_url or "",
        operators=" / ".join(get_adapter(config.adapter).operator_suffixes) or "（无）",
    )

    in_keyring = False
    if secret:
        in_keyring = credentials.set(config.adapter, config.account, secret)

    saved = save_credentials(
        path,
        account=config.account,
        password="" if (secret and in_keyring) else secret,
        adapter=config.adapter,
        template=template,
        clear_password=in_keyring,
    )
    try:
        if os.name != "nt":  # 里面有密码或它的等价物，别给同组/其他人读
            saved.chmod(0o600)
    except OSError:
        pass
    if secret and in_keyring:
        return f"已记到 {saved}（密码存进了系统钥匙串）"
    if secret:
        return f"已记到 {saved}（钥匙串用不了，密码按明文写在里面）"
    return f"已记到 {saved}"


__all__ = ["ask_account", "ask_password", "can_prompt", "commit", "fill"]
