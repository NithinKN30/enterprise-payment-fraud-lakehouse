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
    country="US",
    device_id="DEV1",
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
                country,
                device_id,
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
    # risk_level is kept as an alias of risk_category.
    rows = by_id(client.get("/api/suspicious-transactions").json())

    assert rows["V1"]["risk_level"] == "HIGH"  # 35 + 30
    assert rows["H1"]["risk_level"] == "HIGH"  # 35 + 25 rapid repeat
    assert rows["A1"]["risk_level"] == "MEDIUM"  # 25 rapid repeat
    assert rows["F1"]["risk_level"] == "MEDIUM"  # 25 failed
    for row in rows.values():
        assert row["risk_level"] == row["risk_category"]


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
    assert empty_id_rows[0]["risk_level"] == "CRITICAL"
    assert empty_id_rows[0]["risk_score"] == 90


# ---------------------------------------------------------------------------
# Risk scoring in API responses
# ---------------------------------------------------------------------------

RISK_CATEGORIES = {"LOW", "MEDIUM", "HIGH", "CRITICAL"}


def test_every_transaction_has_risk_fields(client):
    payload = client.get("/api/transactions").json()

    assert len(payload) == 7
    for row in payload:
        assert isinstance(row["risk_score"], int)
        assert 0 <= row["risk_score"] <= 100
        assert row["risk_category"] in RISK_CATEGORIES
        assert isinstance(row["risk_reasons"], list)
        assert row["risk_score"] == min(
            100, sum(reason["points"] for reason in row["risk_reasons"])
        )
        assert row["fraud_reasons"] == [
            reason["description"] for reason in row["risk_reasons"]
        ]


def test_transaction_risk_values(client):
    rows = by_id(client.get("/api/transactions").json())

    expected = {
        "C1": (0, "LOW"),
        "F1": (25, "MEDIUM"),
        "A1": (25, "MEDIUM"),
        "A2": (25, "MEDIUM"),
        "H1": (60, "HIGH"),
        "H2": (25, "MEDIUM"),
        "V1": (65, "HIGH"),
    }
    actual = {
        tid: (row["risk_score"], row["risk_category"]) for tid, row in rows.items()
    }
    assert actual == expected

    assert rows["C1"]["risk_reasons"] == []
    assert rows["H1"]["risk_reasons"] == [
        {"code": "HIGH_VALUE", "description": "High-value transaction", "points": 35},
        {
            "code": "RAPID_REPEAT",
            "description": "Rapid repeat transactions: customer CUST_H made 2 transactions within 60 seconds",
            "points": 25,
        },
    ]


def test_suspicious_transactions_include_risk_fields(client):
    payload = client.get("/api/suspicious-transactions").json()

    assert payload
    for row in payload:
        assert row["risk_score"] > 0
        assert row["risk_reasons"]
        assert row["risk_category"] in RISK_CATEGORIES


def test_transactions_filter_by_risk_category(client):
    high = client.get("/api/transactions?risk_category=HIGH").json()

    assert {row["transaction_id"] for row in high} == {"H1", "V1"}


def test_transactions_invalid_risk_category_is_rejected(client):
    assert client.get("/api/transactions?risk_category=SEVERE").status_code == 422


def test_transactions_status_filter_and_limit_keep_scores(client):
    failed = client.get("/api/transactions?status=failed").json()
    assert [(r["transaction_id"], r["risk_score"]) for r in failed] == [("F1", 25)]

    limited = client.get("/api/transactions?limit=2").json()
    assert len(limited) == 2
    # Scores come from the full dataset: H1 still sees its repeat partner
    # even when that partner is outside the returned page.
    first_page = client.get("/api/transactions?limit=1").json()
    assert first_page[0]["transaction_id"] == "H2"
    assert first_page[0]["risk_score"] == 25


def test_transactions_window_seconds_changes_scores(client):
    rows = by_id(client.get("/api/transactions?window_seconds=5").json())

    assert rows["A1"]["risk_score"] == 0
    assert rows["H1"]["risk_score"] == 35
    assert rows["H1"]["risk_category"] == "MEDIUM"


def test_unusual_pattern_reported_through_api(client):
    for i in range(3):
        insert_row(f"P{i}", "CUST_P", f"2026-10-0{i + 1} 12:00:00", 100.0, country="IN", device_id="DEV_P")
    insert_row("P_ODD", "CUST_P", "2026-10-12 12:00:00", 5000.0, country="AE", device_id="DEV_X")

    rows = by_id(client.get("/api/suspicious-transactions").json())

    assert [r["code"] for r in rows["P_ODD"]["risk_reasons"]] == [
        "UNUSUAL_AMOUNT",
        "NEW_COUNTRY",
        "NEW_DEVICE",
    ]
    assert rows["P_ODD"]["risk_score"] == 50
    assert rows["P_ODD"]["risk_category"] == "HIGH"
    for i in range(3):
        assert f"P{i}" not in rows


def test_risk_summary(client):
    response = client.get("/api/risk-summary")

    assert response.status_code == 200
    body = response.json()
    assert body["total_transactions"] == 7
    assert body["category_counts"] == {"LOW": 1, "MEDIUM": 4, "HIGH": 2, "CRITICAL": 0}
    assert body["average_risk_score"] == round((0 + 25 * 4 + 60 + 65) / 7, 2)
    assert body["categories"] == [
        {"category": "LOW", "min_score": 0, "max_score": 24},
        {"category": "MEDIUM", "min_score": 25, "max_score": 49},
        {"category": "HIGH", "min_score": 50, "max_score": 74},
        {"category": "CRITICAL", "min_score": 75, "max_score": 100},
    ]
    assert body["score_range"] == {"min": 0, "max": 100}


def test_risk_summary_with_empty_database(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "transactions.db")
    database.initialize_database()

    with TestClient(app) as test_client:
        body = test_client.get("/api/risk-summary").json()
        assert test_client.get("/api/transactions").json() == []
        assert test_client.get("/api/suspicious-transactions").json() == []

    assert body["total_transactions"] == 0
    assert body["average_risk_score"] == 0
    assert body["category_counts"] == {"LOW": 0, "MEDIUM": 0, "HIGH": 0, "CRITICAL": 0}


def test_risk_endpoints_reject_bad_window(client):
    for path in ("/api/transactions", "/api/risk-summary"):
        assert client.get(f"{path}?window_seconds=0").status_code == 422
