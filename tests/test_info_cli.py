"""`info` 命令：账号概览与 JSON 字段。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fake_selfservice import FakeSelfTransport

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


def test_info_json(campus: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    use(FakeSelfTransport(), monkeypatch)
    assert run(["info", "--captcha", "1234", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == 1
    assert payload["ok"] is True
    assert payload["account"] == "0814"
    assert payload["status"] == "正常"
    assert payload["plan"] == "校园套餐"
    assert payload["balance"] == "25.50 元"
    assert payload["operator_account"] == "telecom-01"
    assert payload["operator_bound"] is True


def test_info_table(campus: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    use(FakeSelfTransport(), monkeypatch)
    assert run(["info", "--captcha", "1234"]) == 0
    out = capsys.readouterr().out
    assert "账号: 0814" in out
    assert "状态: 正常" in out
    assert "账户余额: 25.50 元" in out


def test_info_reports_changed_page(campus: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    use(FakeSelfTransport(dashboard_html="<html><body>改版了</body></html>"), monkeypatch)
    assert run(["info", "--captcha", "1234"]) == 1
    assert "结构变了" in capsys.readouterr().err
