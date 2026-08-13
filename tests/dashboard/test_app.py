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


@pytest.fixture
def seeded_client(tmp_path):
    from scanner.classifier.skeleton import Identity

    store = Store(tmp_path / "test.db")
    store.create_schema()
    store.record_contract("0xaaa", Identity(length=10289, digest="66ec05e1cc0db80a5ee0"), 100)
    store.record_contract("0xbbb", Identity(length=6660, digest="5093b1e0e624e05956e4"), 101)
    store.commit()
    with TestClient(create_app(store)) as c:
        yield c
    store.close()


def test_rows_endpoint_returns_seeded_data(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert data["columns"] == ["address", "length", "digest", "first_seen_block"]
    assert len(data["rows"]) == 2


def test_rows_endpoint_respects_limit_and_offset(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?limit=1&offset=1")
    data = resp.json()
    assert len(data["rows"]) == 1
    assert data["total"] == 2


def test_rows_endpoint_404s_on_unknown_table(client):
    resp = client.get("/api/tables/secrets/rows")
    assert resp.status_code == 404


def test_index_route_serves_html(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "Scanner Dashboard" in resp.text


def test_rows_endpoint_rejects_negative_limit(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?limit=-1")
    assert resp.status_code == 422  # Validation error


def test_rows_endpoint_rejects_limit_exceeding_max(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?limit=1000")
    assert resp.status_code == 422  # Validation error


def test_rows_endpoint_rejects_negative_offset(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?offset=-5")
    assert resp.status_code == 422  # Validation error


def test_rows_endpoint_accepts_zero_offset(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?offset=0")
    assert resp.status_code == 200


def test_rows_endpoint_accepts_max_limit(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?limit=200")
    assert resp.status_code == 200
