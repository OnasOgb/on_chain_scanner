from pathlib import Path

import pytest

from scanner import cli


@pytest.fixture(autouse=True)
def _no_database_url(monkeypatch):
    # Tests must not depend on a developer-local DATABASE_URL env var.
    monkeypatch.delenv("DATABASE_URL", raising=False)


def test_dashboard_missing_dependencies_prints_actionable_message(tmp_path, monkeypatch, capsys):
    def fake_load(store):
        raise ImportError("no uvicorn")

    monkeypatch.setattr(cli, "_load_dashboard_app", fake_load)
    exit_code = cli._dashboard(tmp_path / "t.db", 8000)
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "dashboard" in captured.err.lower()


def test_dashboard_runs_server_with_resolved_app(tmp_path, monkeypatch):
    calls = {}

    class FakeUvicorn:
        @staticmethod
        def run(app, host, port):
            calls["app"] = app
            calls["host"] = host
            calls["port"] = port

    monkeypatch.setattr(cli, "_load_dashboard_app", lambda store: (FakeUvicorn, "the-app"))
    exit_code = cli._dashboard(tmp_path / "t.db", 9000)
    assert exit_code == 0
    assert calls == {"app": "the-app", "host": "127.0.0.1", "port": 9000}


def test_main_dispatches_dashboard_command_with_resolved_db_path(monkeypatch):
    calls = {}
    monkeypatch.setattr(
        cli, "_dashboard",
        lambda db_path, port: calls.update(db_path=db_path, port=port) or 0,
    )
    exit_code = cli.main(["--db", "custom.db", "dashboard", "--port", "9001"])
    assert exit_code == 0
    assert calls == {"db_path": Path("custom.db"), "port": 9001}


def test_main_dashboard_defaults_to_port_8000(monkeypatch):
    calls = {}
    monkeypatch.setattr(
        cli, "_dashboard",
        lambda db_path, port: calls.update(db_path=db_path, port=port) or 0,
    )
    cli.main(["dashboard"])
    assert calls["port"] == 8000
    assert calls["db_path"] == Path("scanner.db")
