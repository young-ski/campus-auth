"""配置加载与合并。

优先级（后者覆盖前者）: 内置默认值 < 配置文件 < 环境变量 < 命令行参数。

配置文件位置依次尝试:

    --config PATH
    $CAMPUS_AUTH_CONFIG
    ./campus-auth.toml
    %APPDATA%/campus-auth/config.toml   (Windows)
    ~/.config/campus-auth/config.toml

密码建议只放环境变量 `CAMPUS_AUTH_PASSWORD` 或系统钥匙串，配置文件里留空。
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

try:  # 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - 3.10 上走这条
    from ._vendor import tomli as tomllib  # type: ignore[no-redef]

from . import credentials
from .errors import ConfigError

ENV_PASSWORD = "CAMPUS_AUTH_PASSWORD"
ENV_CONFIG = "CAMPUS_AUTH_CONFIG"


def _default_config_paths() -> list[Path]:
    paths = [Path.cwd() / "campus-auth.toml"]
    paths.append(default_config_path())
    return paths


def default_config_path() -> Path:
    """用户级配置路径：放在这里，删掉安装目录也不影响自启。

    和发现顺序里的最后一项是同一个文件，别各写各的。
    """
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        return (
            Path(base) / "campus-auth" / "config.toml"
            if base
            else Path.home() / ".campus-auth.toml"
        )
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "campus-auth" / "config.toml"


@dataclass
class Config:
    adapter: str = "huuc"
    account: str = ""
    password: str = field(default="", repr=False)
    password_source: str = ""  # 只记来源，不记值
    operator: str = "none"
    mac: str = ""
    ip: str = ""
    base_url: str = ""
    self_url: str = ""
    verify_tls: bool = False
    timeout: float = 20.0
    retries: int = 2
    interval: float = 120.0
    jitter: float = 0.3
    probe_host: str = "www.baidu.com"
    mask_urls: bool = True

    def validate(self, need_password: bool = True, need_account: bool = True) -> None:
        missing = []
        if not self.adapter:
            missing.append("adapter")
        if need_account and not self.account:
            missing.append("account")
        if need_password and not self.password:
            missing.append("password")
        if missing:
            raise ConfigError(
                "缺少必填项: "
                + ", ".join(missing)
                + "。在终端里跑会直接问你；一次配好跑 `campus-auth setup`，"
                f"非交互环境用 -a/-p 或设 ${ENV_PASSWORD}。"
            )
        if self.password and not self.password.isascii():
            raise ConfigError(
                "密码里有非 ASCII 字符：门户前端只按 ASCII 取 charCode，"
                "发出去的密文会和浏览器不一致。先把密码改成纯 ASCII。"
            )
        if self.operator and self.operator != "none":
            from .adapters import get_adapter

            if self.operator not in get_adapter(self.adapter).operator_suffixes:
                allowed = ", ".join(["none", *get_adapter(self.adapter).operator_suffixes])
                raise ConfigError(
                    f"适配层 {self.adapter} 不认识运营商 {self.operator!r}，可选: {allowed}"
                )


def find_config_file(explicit: str | os.PathLike[str] | None = None) -> Path | None:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise ConfigError(f"配置文件不存在: {path}")
        return path

    env = os.environ.get(ENV_CONFIG)
    if env:
        path = Path(env)
        if not path.is_file():
            raise ConfigError(f"${ENV_CONFIG} 指向的配置文件不存在: {path}")
        return path

    for path in _default_config_paths():
        if path.is_file():
            return path
    return None


_STRING_FIELDS = {
    "adapter",
    "account",
    "password",
    "operator",
    "mac",
    "ip",
    "base_url",
    "self_url",
    "probe_host",
}


def _coerce(name: str, value: Any) -> Any:
    # `account = 81456789` 这类不加引号的写法很常见，下游 ord(ch) 直接吃不下
    if name in _STRING_FIELDS:
        return value if isinstance(value, str) else str(value)
    if name in {"timeout", "interval", "jitter"}:
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{name} 必须是数字，得到 {value!r}") from exc
    if name == "retries":
        try:
            return max(0, int(value))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"retries 必须是整数，得到 {value!r}") from exc
    if name == "verify_tls":
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    return value


_ALIASES = {
    "school": "adapter",
    "user": "account",
    "pass": "password",
    "weak": "operator",
    "url": "base_url",
}


def load_file(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"配置文件不是合法 TOML（{path}）: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"读不了配置文件 {path}: {exc}") from exc

    section = raw.get("auth", raw)
    known = {f.name for f in fields(Config)}
    values: dict[str, Any] = {}
    for key, value in section.items():
        name = _ALIASES.get(key, key)
        if name not in known:
            continue
        values[name] = _coerce(name, value)
    return values


def load(
    config_path: str | os.PathLike[str] | None = None,
    overrides: dict[str, Any] | None = None,
) -> Config:
    """组装最终配置。`overrides` 里值为 None 的项会被忽略。"""
    config = Config()

    path = find_config_file(config_path)
    if path is not None:
        for key, value in load_file(path).items():
            setattr(config, key, value)

    if config.password:
        config.password_source = "配置文件"

    overrides = overrides or {}
    for key, value in overrides.items():
        if value is None:
            continue
        if not hasattr(config, key):
            raise ConfigError(f"未知配置项: {key}")
        setattr(config, key, _coerce(key, value))

    # 优先级：命令行 > 环境变量 > 配置文件 > 钥匙串。
    # 钥匙串必须最后查 —— 它的键里带账号，而账号可能刚被命令行改过。
    if "password" in overrides:
        config.password_source = "命令行"
    elif os.environ.get(ENV_PASSWORD):
        config.password = os.environ[ENV_PASSWORD]
        config.password_source = f"${ENV_PASSWORD}"
    elif not config.password:
        config.password = credentials.get(config.adapter, config.account)
        if config.password:
            config.password_source = "系统钥匙串"

    return config


# ---------- 回写 ----------

# 这些别名写在配置里也认，回写时要改它们而不是另起一行
_ACCOUNT_KEYS = ("account", "user")
_PASSWORD_KEYS = ("password", "pass")

SKELETON = """\
# campus-auth 配置。密码建议放系统钥匙串（`campus-auth password`）。
adapter = "{adapter}"
account = ""
password = ""
"""


def config_target(explicit: str | os.PathLike[str] | None = None) -> Path:
    """回写该落到哪个文件：显式给的 > 已有的 > 用户级默认位置。"""
    if explicit:
        return Path(explicit)
    existing = find_config_file()
    return existing if existing is not None else default_config_path()


def _toml_str(value: str) -> str:
    """写成 TOML 基本字符串。密码限定 ASCII，只需管引号和反斜杠。"""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _set_line(text: str, keys: tuple[str, ...], value: str) -> str:
    """改一行（认别名，改的是原来那个键名）；没有就按第一个键补一行。"""
    pattern = re.compile(rf"^\s*({'|'.join(keys)})\s*=.*$", re.MULTILINE)
    if pattern.search(text):
        # 用函数做替换：re.sub 会把替换串里的 `\` 再吃一遍，`\"` 会退化成 `"`
        return pattern.sub(lambda m: f"{m.group(1)} = {value}", text, count=1)
    if text and not text.endswith("\n"):
        text += "\n"
    return text + f"{keys[0]} = {value}\n"


def save_credentials(
    path: Path,
    *,
    account: str = "",
    password: str = "",
    adapter: str = "",
    template: str | None = None,
    clear_password: bool = False,
) -> Path:
    """把学号（和密码，若给）写回配置文件。

    `clear_password` 用于"密码已经进了钥匙串"那种情况：文件里别留旧明文。
    """
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"读不了配置文件 {path}: {exc}") from exc
    else:
        text = template or SKELETON.format(adapter=adapter or "huuc")

    if account:
        text = _set_line(text, _ACCOUNT_KEYS, _toml_str(account))
    if password:
        text = _set_line(text, _PASSWORD_KEYS, _toml_str(password))
    elif clear_password:
        text = _set_line(text, _PASSWORD_KEYS, '""')

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"写不了配置文件 {path}: {exc}") from exc
    return path
