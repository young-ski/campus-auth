"""缺账号/密码时在终端里问，登录成功后才落盘。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fake_transport import patch_send
from toml_compat import tomllib

from campus_auth import cli, net
from campus_auth.commands import _prompt
from campus_auth.config import Config, config_target, save_credentials
from campus_auth.errors import ConfigError

IP = "10.138.14.27"


class Tty:
    def isatty(self) -> bool:
        return True

    def readline(self) -> str:  # pragma: no cover - 用 input() 模拟
        return ""


class NotTty(Tty):
    def isatty(self) -> bool:
        return False


@pytest.fixture
def campus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """没有配置文件的环境：APPDATA 指到 tmp。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "appdata"))
    monkeypatch.delenv("CAMPUS_AUTH_CONFIG", raising=False)
    monkeypatch.delenv("CAMPUS_AUTH_PASSWORD", raising=False)
    monkeypatch.setattr(net, "local_ip", lambda host, port=80, timeout=5: IP)
    monkeypatch.setattr(net, "local_mac", lambda ip=None: "aabbccddeeff")
    monkeypatch.setattr(net, "current_ssid", lambda: "UCLINK")
    monkeypatch.setattr(net, "reachable", lambda *a, **k: True)
    return tmp_path


def tty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", Tty())


def pipe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", NotTty())


def answers(monkeypatch: pytest.MonkeyPatch, *lines: str) -> None:
    queue = list(lines)
    monkeypatch.setattr("builtins.input", lambda _prompt="": queue.pop(0) if queue else "")


def secret(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setattr(_prompt.getpass, "getpass", lambda _p: value)


def portal(monkeypatch: pytest.MonkeyPatch, *, ok: bool = True) -> dict:
    state = {"online": False, "logins": 0}

    def handler(url: str, _data):
        if "online_list" in url:
            rows = [{"online_ip": IP, "user_account": "0814"}] if state["online"] else []
            return (200, f'cb({{"list": {json.dumps(rows)}}})')
        if "portal/login" in url:
            state["logins"] += 1
            state["online"] = ok
            body = (
                'cb({"result":1,"ret_code":0,"msg":"认证成功"})'
                if ok
                else 'cb({"result":0,"ret_code":1,"msg":"账号或密码错误"})'
            )
            return (200, body)
        return (200, '{"result":1}')

    patch_send(monkeypatch, handler)
    return state


def saved_config(tmp: Path) -> Path:
    return tmp / "appdata" / "campus-auth" / "config.toml"


# ---------- can_prompt ----------


def test_json_never_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    args = type("A", (), {"json": True})()
    assert _prompt.can_prompt(args) is False


def test_password_stdin_never_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    args = type("A", (), {"json": False, "password_stdin": True})()
    assert _prompt.can_prompt(args) is False


def test_pipe_never_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    pipe(monkeypatch)
    args = type("A", (), {"json": False})()
    assert _prompt.can_prompt(args) is False


def test_tty_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    args = type("A", (), {"json": False})()
    assert _prompt.can_prompt(args) is True


# ---------- fill ----------


def test_fill_asks_both(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "0814")
    secret(monkeypatch, "pw")
    config = Config()
    asked = _prompt.fill(config, type("A", (), {})())
    assert asked == "account+password"
    assert config.account == "0814"
    assert config.password == "pw"


def test_fill_only_asks_the_account_when_the_password_is_not_needed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "0814")
    monkeypatch.setattr(_prompt.getpass, "getpass", lambda _p: pytest.fail("不该问密码"))
    config = Config()
    assert _prompt.fill(config, type("A", (), {})(), need_password=False) == "account"


def test_fill_keeps_an_existing_password(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "0814")
    monkeypatch.setattr(_prompt.getpass, "getpass", lambda _p: pytest.fail("不该问密码"))
    config = Config()
    config.password = "from-keyring"
    assert _prompt.fill(config, type("A", (), {})()) == "account"
    assert config.password == "from-keyring"


def test_fill_strips_an_accidental_suffix(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "0814@cmcc")
    secret(monkeypatch, "pw")
    config = Config()
    _prompt.fill(config, type("A", (), {})())
    assert config.account == "0814"


def test_fill_retries_a_bad_account(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "abc", "0814")
    secret(monkeypatch, "pw")
    config = Config()
    _prompt.fill(config, type("A", (), {})())
    assert config.account == "0814"


def test_fill_gives_up_after_three_bad_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "a", "b", "c")
    with pytest.raises(ConfigError, match="学号"):
        _prompt.fill(Config(), type("A", (), {})())


def test_fill_aborts_when_the_password_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "0814")
    secret(monkeypatch, "")
    with pytest.raises(ConfigError, match="密码"):
        _prompt.fill(Config(), type("A", (), {})())


def test_fill_aborts_on_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)

    def eof(_prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    with pytest.raises(ConfigError, match="取消"):
        _prompt.fill(Config(), type("A", (), {})())


def test_fill_does_not_touch_stdin_when_piped(monkeypatch: pytest.MonkeyPatch) -> None:
    pipe(monkeypatch)
    monkeypatch.setattr("builtins.input", lambda _p="": pytest.fail("不该问"))
    assert _prompt.fill(Config(), type("A", (), {})()) == ""


# ---------- 落盘 ----------


def test_save_credentials_keeps_other_settings(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text(
        'adapter = "huuc"\naccount = ""\npassword = ""\ninterval = 300\n',
        encoding="utf-8",
    )
    save_credentials(path, account="0814", password="pw")
    text = path.read_text(encoding="utf-8")
    assert 'account = "0814"' in text
    assert 'password = "pw"' in text
    assert "interval = 300" in text  # 用户自己的设置不能被冲掉


def test_save_credentials_updates_an_alias_line(tmp_path: Path) -> None:
    """老配置可能写成 `user = ...`，别在下面再补一行 account。"""
    path = tmp_path / "c.toml"
    path.write_text('user = "old"\npass = "old"\n', encoding="utf-8")
    save_credentials(path, account="0814", password="pw")
    text = path.read_text(encoding="utf-8")
    assert text.count("account") == 0
    assert 'user = "0814"' in text
    assert 'pass = "pw"' in text


def test_save_credentials_escapes_the_password(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text('account = ""\npassword = ""\n', encoding="utf-8")
    save_credentials(path, account="0814", password='a"b\\c')
    assert tomllib.loads(path.read_text(encoding="utf-8"))["password"] == 'a"b\\c'


def test_save_credentials_creates_the_file_from_a_template(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "c.toml"
    save_credentials(
        path, account="0814", template='adapter = "huuc"\naccount = ""\npassword = ""\n'
    )
    assert tomllib.loads(path.read_text(encoding="utf-8"))["account"] == "0814"


def test_save_credentials_clears_a_plaintext_password(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text('account = "0814"\npassword = "old"\n', encoding="utf-8")
    save_credentials(path, account="0814", clear_password=True)
    assert tomllib.loads(path.read_text(encoding="utf-8"))["password"] == ""


def test_config_target_prefers_explicit_then_existing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    explicit = tmp_path / "x.toml"
    assert config_target(str(explicit)) == explicit

    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "appdata"))
    existing = tmp_path / "appdata" / "campus-auth" / "config.toml"
    existing.parent.mkdir(parents=True)
    existing.write_text('adapter = "huuc"\n', encoding="utf-8")
    assert config_target(None) == existing


# ---------- 命令里的行为 ----------


def test_login_prompts_and_saves_on_success(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "0814")
    secret(monkeypatch, "pw")
    portal(monkeypatch)
    assert cli.main(["login"]) == 0
    out = capsys.readouterr().out
    assert "学号（纯数字）" in out or "0814" in out
    config = tomllib.loads(saved_config(campus).read_text(encoding="utf-8"))
    assert config["account"] == "0814"
    assert "已记到" in out


def test_login_does_not_save_a_rejected_password(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "0814")
    secret(monkeypatch, "wrong")
    portal(monkeypatch, ok=False)
    assert cli.main(["login"]) == 1
    assert not saved_config(campus).exists()
    assert "已记到" not in capsys.readouterr().out


def test_second_login_does_not_ask_again(campus: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    answers(monkeypatch, "0814")
    secret(monkeypatch, "pw")
    portal(monkeypatch)
    assert cli.main(["login"]) == 0

    # 第二轮：配置里已经有账号，钥匙串里有密码，不该再问
    monkeypatch.setattr("builtins.input", lambda _p="": pytest.fail("不该再问学号"))
    monkeypatch.setattr(_prompt.getpass, "getpass", lambda _p: pytest.fail("不该再问密码"))
    assert cli.main(["login"]) == 0


def test_piped_login_still_fails_fast(campus: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pipe(monkeypatch)
    monkeypatch.setattr("builtins.input", lambda _p="": pytest.fail("不该问"))
    portal(monkeypatch)
    assert cli.main(["login"]) == 2


def test_json_login_does_not_prompt(campus: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tty(monkeypatch)
    monkeypatch.setattr("builtins.input", lambda _p="": pytest.fail("--json 不该问"))
    portal(monkeypatch)
    assert cli.main(["login", "--json"]) == 2


def test_status_asks_the_account_but_does_not_save(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """只读命令验证不了密码，所以问学号但不落盘。"""
    tty(monkeypatch)
    answers(monkeypatch, "0814")
    portal(monkeypatch)
    assert cli.main(["status"]) in {0, 1}
    assert not saved_config(campus).exists()


def test_already_online_saves_the_account_but_not_the_password(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """已经在线时没真正登录过，密码没被验证，只记学号。"""
    tty(monkeypatch)
    answers(monkeypatch, "0814")
    secret(monkeypatch, "pw")
    state = portal(monkeypatch)
    state["online"] = True
    assert cli.main(["login"]) == 0
    out = capsys.readouterr().out
    assert "密码这次没验证" in out
    config = tomllib.loads(saved_config(campus).read_text(encoding="utf-8"))
    assert config["account"] == "0814"
    assert config["password"] == ""
