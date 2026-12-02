"""Admin console tests: default account, sessions, password, config writes."""

from __future__ import annotations

from pathlib import Path

import pytest

from binancetrade.api.admin import AdminAuth, AdminError, AdminService
from binancetrade.api.config import PaperConfig, Settings


class FakeStore:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def audit(self, action: str, detail: str, *, actor: str = "local") -> None:
        self.events.append((action, detail))

    def list_audit(self, *, limit: int = 60) -> list[dict]:
        return [{"ts": "2026-01-01T00:00:00Z", "action": a, "detail": d} for a, d in self.events[-limit:]]




class FakePaper:
    def __init__(self) -> None:
        self.resets: list[dict] = []

    def snapshot(self) -> dict:
        return {
            "status": "running",
            "symbols": ["AAA_USDT", "BBB_USDT"],
            "account": {"equity": 10_000.0, "fees": 0.0, "funding": 0.0, "realized": 0.0},
            "config": {"symbols": ["AAA_USDT", "BBB_USDT"], "capital": 10_000, "levels": 20},
        }

    def reset(self, overrides: dict | None = None) -> dict:
        self.resets.append(overrides or {})
        return self.snapshot()

    def start(self, **_: object) -> dict:
        return self.snapshot()

    def stop(self) -> dict:
        return self.snapshot()


def make_service(tmp_path: Path) -> tuple[AdminService, FakePaper, FakeStore]:
    settings = Settings(
        data_dir=tmp_path / "data",
        var_dir=tmp_path / "var",
        web_dir=tmp_path / "dist",
        token="panel-token",
        env_path=tmp_path / ".env",
        paper=PaperConfig(),
    )
    store = FakeStore()
    paper = FakePaper()
    service = AdminService(settings, store, paper)
    return service, paper, store


def test_default_credentials_and_session(tmp_path: Path) -> None:
    auth = AdminAuth(tmp_path / "admin.db")
    assert auth.username() == "admin"
    assert auth.default_password() is True

    with pytest.raises(AdminError):
        auth.login("admin", "wrong")

    token = auth.login("admin", "admin")
    assert auth.check(token) is True
    auth.logout(token)
    assert auth.check(token) is False


def test_password_change_rejects_default_and_old_password(tmp_path: Path) -> None:
    auth = AdminAuth(tmp_path / "admin.db")
    token = auth.login("admin", "admin")
    with pytest.raises(AdminError):
        auth.change_password(token, "admin", "admin")
    with pytest.raises(AdminError):
        auth.change_password(token, "wrong", "newpass")
    auth.change_password(token, "admin", "newpass")
    assert auth.default_password() is False
    with pytest.raises(AdminError):
        auth.login("admin", "admin")
    assert auth.login("admin", "newpass")


def test_admin_can_update_paper_symbols_and_reset(tmp_path: Path) -> None:
    service, paper, _ = make_service(tmp_path)
    result = service.save_paper(
        {"symbols": ["SKHY_USDT", "GOOGL_USDT"], "capital": 5000, "levels": 10}
    )
    assert result["config"] is not None
    assert paper.resets[-1]["symbols"] == ["SKHY_USDT", "GOOGL_USDT"]
    text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "BINANCETRADE_PAPER_SYMBOLS=SKHY_USDT,GOOGL_USDT" in text
    assert "BINANCETRADE_PAPER_CAPITAL=5000.0" in text


def test_token_rotation_updates_var_and_env(tmp_path: Path) -> None:
    service, _, _ = make_service(tmp_path)
    result = service.rotate_token()
    token = result["token"]
    assert (tmp_path / "var" / "token").read_text(encoding="utf-8").strip() == token
    assert f"BINANCETRADE_TOKEN={token}" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert service.settings.token == token
