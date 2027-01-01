"""`devices` 命令：列表、JSON、踢下线、验证码失败。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fake_selfservice import PNG, FakeSelfTransport

from campus_auth import cli, net
from campus_auth.commands import selfservice as selfservice_cmd
from campus_auth.selfservice import SelfServiceClient

IP = "10.138.14.27"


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


def use(fake: FakeSelfTransport, monkeypatch: pytest.MonkeyPatch) -> None:
    def factory(url: str, **kwargs) -> SelfServiceClient:
        kwargs.pop("verify_tls", None)
        return SelfServiceClient(url, transport=fake, **kwargs)

    monkeypatch.setattr(selfservice_cmd, "SelfServiceClient", factory)


def run(argv: list[str]) -> int:
    return cli.main(argv)


def test_devices_json(campus: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    use(FakeSelfTransport(), monkeypatch)
    assert run(["devices", "--captcha", "1234", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == 1
    assert payload["count"] == 2
    assert payload["sessions"][0]["current"] is True
    assert payload["sessions"][1]["current"] is False
    assert payload["sessions"][0]["session_id"] == "9001"


def test_devices_kick_one(campus: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    fake = FakeSelfTransport()
    use(fake, monkeypatch)
    assert run(["devices", "--captcha", "1234", "--kick", "9002", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert fake.kicked == ["9002"]
    assert payload["kicked"][0]["ok"] is True


def test_devices_kick_others_skips_current(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    fake = FakeSelfTransport()
    use(fake, monkeypatch)
    assert run(["devices", "--captcha", "1234", "--kick-others", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert fake.kicked == ["9002"]
    assert payload["ok"] is True


def test_devices_dry_run_does_not_kick(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    fake = FakeSelfTransport()
    use(fake, monkeypatch)
    assert run(["devices", "--captcha", "1234", "--kick-others", "--dry-run", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert fake.kicked == []
    assert payload["dry_run"] is True


def test_devices_without_captcha_asks_and_exits_2(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    use(FakeSelfTransport(), monkeypatch)
    assert run(["devices"]) == 2
    captured = capsys.readouterr()
    assert "验证码图片" in captured.err
    assert "验证码" in captured.err
    assert (Path(campus) / "campus-auth-captcha.png").exists() is False
    # 图片落在系统临时目录，不污染工作目录
    assert "campus-auth-captcha.png" in captured.err


def test_devices_wrong_password_exits_1(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    use(FakeSelfTransport(auth_error=True), monkeypatch)
    assert run(["devices", "--captcha", "1234"]) == 1
    assert "账号或密码" in capsys.readouterr().err


class _CaptchaTty:
    def isatty(self):
        return True

    def readline(self):
        return "1234\n"


def test_captcha_image_opens_automatically(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    opened: list[Path] = []
    use(FakeSelfTransport(), monkeypatch)
    monkeypatch.setattr(selfservice_cmd, "_can_prompt", lambda _args: True)
    monkeypatch.setattr(selfservice_cmd, "open_image", lambda path: opened.append(path) or True)
    monkeypatch.setattr(selfservice_cmd.sys, "stdin", _CaptchaTty())

    assert run(["devices", "--json"]) == 0
    assert len(opened) == 1
    assert opened[0].name == "campus-auth-captcha.png"
    assert opened[0].read_bytes() == PNG


def test_no_open_captcha_flag_skips_viewer(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    opened: list[Path] = []
    use(FakeSelfTransport(), monkeypatch)
    monkeypatch.setattr(selfservice_cmd, "_can_prompt", lambda _args: True)
    monkeypatch.setattr(selfservice_cmd, "open_image", lambda path: opened.append(path) or True)
    monkeypatch.setattr(selfservice_cmd.sys, "stdin", _CaptchaTty())

    assert run(["devices", "--json", "--no-open-captcha"]) == 0
    assert opened == []


def test_devices_prompts_when_the_account_is_missing(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """`campus-auth devices` 没配账号时直接在终端问，登录成功后记下来。"""
    import sys as _sys

    from campus_auth.commands import _prompt

    class Tty:
        def isatty(self):
            return True

        def readline(self):
            return ""

    monkeypatch.chdir(campus)
    monkeypatch.delenv("CAMPUS_AUTH_CONFIG", raising=False)
    monkeypatch.setenv("APPDATA", str(campus / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(campus / "appdata"))
    monkeypatch.setattr(_sys, "stdin", Tty())
    fed = iter(["0814"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(fed, ""))
    monkeypatch.setattr(_prompt.getpass, "getpass", lambda _p: "pw")

    use(FakeSelfTransport(), monkeypatch)
    assert run(["devices", "--captcha", "1234"]) == 0
    out = capsys.readouterr().out
    assert "已记到" in out
    saved = campus / "appdata" / "campus-auth" / "config.toml"
    assert 'account = "0814"' in saved.read_text(encoding="utf-8")


def test_devices_does_not_save_when_the_login_is_rejected(
    campus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys as _sys

    from campus_auth.commands import _prompt

    class Tty:
        def isatty(self):
            return True

        def readline(self):
            return ""

    monkeypatch.chdir(campus)
    monkeypatch.delenv("CAMPUS_AUTH_CONFIG", raising=False)
    monkeypatch.setenv("APPDATA", str(campus / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(campus / "appdata"))
    monkeypatch.setattr(_sys, "stdin", Tty())
    fed = iter(["0814"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(fed, ""))
    monkeypatch.setattr(_prompt.getpass, "getpass", lambda _p: "pw")

    use(FakeSelfTransport(auth_error=True), monkeypatch)
    assert run(["devices", "--captcha", "1234"]) != 0
    assert not (campus / "appdata" / "campus-auth" / "config.toml").exists()
