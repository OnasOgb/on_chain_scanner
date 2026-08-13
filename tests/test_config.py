from pathlib import Path

import pytest

from scanner.config import Config, resolve_db_path


@pytest.fixture(autouse=True)
def _no_dotenv(monkeypatch):
    # Tests must never depend on a developer-local .env file. Without this,
    # Config.load()'s call to load_dotenv() would read the repo's real .env
    # and repopulate os.environ after monkeypatch.delenv, making the
    # missing-endpoint test pass or fail depending on the developer's machine.
    monkeypatch.setattr("scanner.config.load_dotenv", lambda *a, **k: None)


def test_load_reads_endpoints_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    cfg = Config.load(db_path=tmp_path / "s.db")
    assert cfg.public_rpc == "https://public.example"
    assert cfg.quicknode_https == "https://paid.example"


def test_verified_chain_constants_are_present(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    cfg = Config.load(db_path=tmp_path / "s.db")
    assert cfg.pool_manager == "0x8366a39cc670b4001a1121b8f6a443a643e40951"
    assert cfg.initialize_topic == (
        "0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438"
    )


def test_missing_endpoint_raises_with_actionable_message(tmp_path, monkeypatch):
    monkeypatch.delenv("PUBLIC_RPC", raising=False)
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    try:
        Config.load(db_path=tmp_path / "s.db")
    except ValueError as exc:
        assert "PUBLIC_RPC" in str(exc)
        assert ".env" in str(exc)
    else:
        raise AssertionError("expected ValueError for missing PUBLIC_RPC")


def test_launchpad_selectors_default_empty(tmp_path, monkeypatch):
    # Intentionally empty: discriminative selectors are mined from the labelled
    # corpus in Task 11, not guessed up front.
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    assert Config.load(db_path=tmp_path / "s.db").launchpad_selectors == frozenset()


def test_resolve_db_path_defaults_to_scanner_db():
    assert resolve_db_path(None) == Path("scanner.db")


def test_resolve_db_path_wraps_sqlite_string_in_path():
    assert resolve_db_path("custom.db") == Path("custom.db")


def test_resolve_db_path_leaves_postgres_url_as_string():
    url = "postgresql://user:pass@host/db"
    assert resolve_db_path(url) == url
