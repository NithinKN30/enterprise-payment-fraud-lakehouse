import sqlite3

import pytest
from fastapi.testclient import TestClient

import backend.database as database
from backend.app import app


INSERT_SQL = """
INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def insert_row(
    transaction_id,
    customer_id,
    timestamp,
    amount,
    status="SUCCESS",
):
    connection = database.get_connection()
    try:
        connection.execute(
            INSERT_SQL,
            (
                transaction_id,
                customer_id,
                "MERCH1",
                timestamp,
                amount,
                "USD",
                "CARD",
                "PURCHASE",
                "US",
                "DEV1",
                status,
            ),
        )
        connection.commit()
    finally:
        connection.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "transactions.db")

    database.initialize_database()

    # Burst of two from CUST_A, 30 seconds apart. Both should be flagged.
    insert_row("A1", "CUST_A", "2026-10-13 10:15:00", 100.0)
    insert_row("A2", "CUST_A", "2026-10-13 10:15:30", 100.0)

    # High-value, repeated within the window: gets both reasons.
    insert_row("H1", "CUST_H", "2026-10-13 11:00:00", 20000.0)
    insert_row("H2", "CUST_H", "2026-10-13 11:00:10", 100.0)

    # Clean, non-repeating transaction for a different customer.
    insert_row("C1", "CUST_C", "2026-10-13 09:00:00", 25.0)

    # Failed transaction, no repeat.
    insert_row("F1", "CUST_F", "2026-10-13 08:00:00", 75.0, status="FAILED")

    # Very high, no repeat: risk_level HIGH.
    insert_row("V1", "CUST_V", "2026-10-13 07:00:00", 60000.0)

    with TestClient(app) as test_client:
        yield test_client


def by_id(payload):
    return {row["transaction_id"]: row for row in payload}


def test_rapid_repeat_reason_appears_for_burst(client):
    response = client.get("/api/suspicious-transactions")

    assert response.status_code == 200
    rows = by_id(response.json())

    assert "A1" in rows and "A2" in rows
    for transaction_id in ("A1", "A2"):
        reasons = rows[transaction_id]["fraud_reasons"]
        assert any(
            r.startswith("Rapid repeat transactions") and "CUST_A" in r
            for r in reasons
        )


def test_existing_reasons_still_appear(client):
    rows = by_id(client.get("/api/suspicious-transactions").json())

    assert rows["H1"]["fraud_reasons"] == [
        "High-value transaction",
        "Rapid repeat transactions: customer CUST_H made 2 transactions within 60 seconds",
    ]
    assert rows["F1"]["fraud_reasons"] == ["Failed transaction"]
    assert "Very high transaction amount" in rows["V1"]["fraud_reasons"]


def test_clean_non_repeat_transaction_absent(client):
    rows = by_id(client.get("/api/suspicious-transactions").json())

    assert "C1" not in rows


def test_risk_level_is_correct(client):
    rows = by_id(client.get("/api/suspicious-transactions").json())

    assert rows["V1"]["risk_level"] == "HIGH"
    assert rows["H1"]["risk_level"] == "MEDIUM"
    assert rows["A1"]["risk_level"] == "MEDIUM"
    assert rows["F1"]["risk_level"] == "MEDIUM"


def test_results_ordered_by_timestamp_desc(client):
    payload = client.get("/api/suspicious-transactions").json()
    timestamps = [row["transaction_timestamp"] for row in payload]

    assert timestamps
    assert timestamps == sorted(timestamps, reverse=True)


def test_window_seconds_query_param_changes_outcome(client):
    # A1 and A2 are 30 seconds apart: flagged with the default 60s window.
    default_rows = by_id(client.get("/api/suspicious-transactions").json())
    assert "A1" in default_rows

    # With a 10 second window they are no longer within range of each other.
    narrow_rows = by_id(
        client.get("/api/suspicious-transactions?window_seconds=10").json()
    )
    assert "A1" not in narrow_rows
    assert "A2" not in narrow_rows

    # Failed/high-value rows are unaffected by the window.
    assert "F1" in narrow_rows
    assert "V1" in narrow_rows


def test_window_seconds_out_of_range_is_rejected(client):
    assert client.get("/api/suspicious-transactions?window_seconds=0").status_code == 422
    assert client.get("/api/suspicious-transactions?window_seconds=86401").status_code == 422


def test_row_with_empty_transaction_id_keeps_original_reasons(client):
    # Regression: the schema allows an empty transaction_id, and such a row
    # used to disappear from this endpoint.
    insert_row("", "CUST_E", "2026-10-13 06:00:00", 70000.0, status="FAILED")

    payload = client.get("/api/suspicious-transactions").json()
    empty_id_rows = [row for row in payload if row["transaction_id"] == ""]

    assert len(empty_id_rows) == 1
    assert empty_id_rows[0]["fraud_reasons"] == [
        "High-value transaction",
        "Failed transaction",
        "Very high transaction amount",
    ]
    assert empty_id_rows[0]["risk_level"] == "HIGH"
