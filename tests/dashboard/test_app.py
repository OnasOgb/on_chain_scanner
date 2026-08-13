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
    assert [t["name"] for t in data] == ["contracts", "identities", "pools", "tokens", "cursors"]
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
    assert "Loading…" in resp.text
    assert "setLoading" in resp.text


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


def test_rows_endpoint_filters_by_created_block(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?from_block=101")
    data = resp.json()
    assert data["total"] == 1
    assert data["rows"][0][0] == "0xbbb"
    assert data["rows"][0][3] == 101


def test_rows_endpoint_filters_by_search(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?q=aaa")
    data = resp.json()
    assert data["total"] == 1
    assert data["rows"][0][0] == "0xaaa"


def test_rows_endpoint_sorts_by_column(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?sort=address&order=asc")
    data = resp.json()
    assert data["sort"] == "address"
    assert data["order"] == "asc"
    assert [row[0] for row in data["rows"]] == ["0xaaa", "0xbbb"]


def test_rows_endpoint_default_sort_is_newest_block(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows")
    data = resp.json()
    assert data["sort"] == "first_seen_block"
    assert data["order"] == "desc"
    assert [row[0] for row in data["rows"]] == ["0xbbb", "0xaaa"]


def test_rows_endpoint_rejects_unknown_sort_column(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?sort=drop_table")
    assert resp.status_code == 400


def test_pools_payload_includes_created_at_and_token_symbols(tmp_path):
    store = Store(tmp_path / "test.db")
    store.create_schema()
    zero = "0x" + "00" * 20
    token = "0x" + "11" * 20
    store.set_meta("genesis_unix", "1700000000")
    store.set_meta("block_ms", "100")
    store.record_pool(
        "0x" + "aa" * 32, "0xhook", zero, token, 10,
        deployer="0x" + "dd" * 20, tx_hash="0x" + "ee" * 32,
    )
    store.upsert_token(zero, "Native", "ETH", 1)
    store.upsert_token(token, "USD Coin", "USDC", 1)
    store.commit()
    from fastapi.testclient import TestClient
    with TestClient(create_app(store)) as client:
        resp = client.get("/api/tables/pools/rows?q=USDC")
        data = resp.json()
        assert data["total"] == 1
        row = dict(zip(data["columns"], data["rows"][0]))
        assert row["created_at"] == "2023-11-14T22:13:21Z"
        assert row["token0_symbol"] == "ETH"
        assert row["token1_symbol"] == "USDC"
        assert row["deployer"] == "0x" + "dd" * 20
    store.close()


def test_rows_endpoint_filters_identities_by_label(tmp_path):
    store = Store(tmp_path / "test.db")
    store.create_schema()
    store._conn.execute(
        "INSERT INTO identities (length, digest, label, score, permissions, bonding_curve, reasons) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (100, "aaa", "LAUNCHPAD", 90, 0, 1, "bonding_curve"),
    )
    store._conn.execute(
        "INSERT INTO identities (length, digest, label, score, permissions, bonding_curve, reasons) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (200, "bbb", "CANDIDATE", 40, 0, 0, "observed_as_hook"),
    )
    store.commit()
    from fastapi.testclient import TestClient
    with TestClient(create_app(store)) as client:
        resp = client.get("/api/tables/identities/rows?label=LAUNCHPAD&min_score=60")
        data = resp.json()
        assert data["total"] == 1
        assert data["rows"][0][2] == "LAUNCHPAD"
    store.close()
