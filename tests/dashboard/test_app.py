import pytest
from fastapi.testclient import TestClient

from scanner.dashboard.app import create_app
from scanner.store import Store


@pytest.fixture
def client(tmp_path):
    store = Store(tmp_path / "test.db")
    store.create_schema()
    with TestClient(create_app(store)) as c:
        yield c
    store.close()


def test_list_tables_returns_all_four_with_columns(client):
    resp = client.get("/api/tables")
    assert resp.status_code == 200
    data = resp.json()
    assert [t["name"] for t in data] == ["contracts", "identities", "pools", "cursors"]
    contracts = next(t for t in data if t["name"] == "contracts")
    assert [col["name"] for col in contracts["columns"]] == [
        "address", "length", "digest", "first_seen_block",
    ]
