"""`usage` 命令：日期范围、JSON、CSV。"""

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


def test_usage_json(campus: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    use(FakeSelfTransport(), monkeypatch)
    assert (
        run(
            [
                "usage",
                "--captcha",
                "1234",
                "--from",
                "2026-01-01",
                "--to",
                "2026-01-31",
                "--json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == 1
    assert payload["total"] == 2
    assert payload["returned"] == 2
    assert payload["summary"]["domestic_down_mb"] == 20
    assert payload["rows"][0]["login_time"] == "2026-01-01 10:00:00"
    assert payload["rows"][0]["terminal_type"] == "PC"


def test_usage_csv(campus: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    use(FakeSelfTransport(), monkeypatch)
    target = campus / "usage.csv"
    assert (
        run(
            [
                "usage",
                "--captcha",
                "1234",
                "--from",
                "2026-01-01",
                "--to",
                "2026-01-31",
                "-e",
                str(target),
            ]
        )
        == 0
    )
    text = target.read_text(encoding="utf-8-sig")
    assert text.startswith("上线时间,下线时间,IP,MAC")
    assert "10.138.14.27" in text
    assert "CSV 已写到" in capsys.readouterr().err


def test_usage_rejects_csv_and_json_together(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    use(FakeSelfTransport(), monkeypatch)
    assert run(["usage", "--captcha", "1234", "-e", "-", "--json"]) == 2
    assert "二选一" in capsys.readouterr().err


def test_usage_rejects_reversed_dates(
    campus: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    use(FakeSelfTransport(), monkeypatch)
    assert run(["usage", "--captcha", "1234", "--from", "2026-02-01", "--to", "2026-01-01"]) == 2
    assert "不能晚于" in capsys.readouterr().err


def test_usage_empty_result(campus: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    use(FakeSelfTransport(usage={"total": 0, "summary": {}, "rows": []}), monkeypatch)
    assert run(["usage", "--captcha", "1234", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["returned"] == 0
    assert payload["truncated"] is False
