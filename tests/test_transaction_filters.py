"""
Tests for the dashboard's transaction search and filters
(GET /api/transactions): search by transaction ID or customer ID, payment
method, status and risk category, alone and combined, plus checks that the
other dashboard endpoints are unaffected.
"""

import pytest
from fastapi.testclient import TestClient

import backend.database as database
from backend.app import app, filter_transactions


# (transaction_id, customer_id, timestamp, amount, payment_method, status)
# Timestamps are days apart and no customer has more than three rows, so
# only the amount and status rules contribute to the risk score.
ROWS = [
    ("TXN1001", "CUST_A", "2026-10-01 10:00:00", 100.0, "UPI", "SUCCESS"),  # 0 LOW
    ("TXN1002", "CUST_A", "2026-10-02 10:00:00", 75.0, "CARD", "FAILED"),  # 25 MEDIUM
    ("TXN1003", "CUST_B", "2026-10-03 10:00:00", 60000.0, "UPI", "FAILED"),  # 90 CRITICAL
    ("TXN1004", "CUST_B", "2026-10-04 10:00:00", 60000.0, "CARD", "SUCCESS"),  # 65 HIGH
    ("TXN2001", "CUST_C", "2026-10-05 10:00:00", 50.0, "NETBANKING", "SUCCESS"),  # 0 LOW
    ("TXN2002", "CUST_C", "2026-10-06 10:00:00", 20000.0, "UPI", "SUCCESS"),  # 35 MEDIUM
    ("PAY3001", "CUST_AB", "2026-10-07 10:00:00", 80.0, "CARD", "SUCCESS"),  # 0 LOW
    ("PAY3002", "TXN_USER", "2026-10-08 10:00:00", 90.0, "UPI", "FAILED"),  # 25 MEDIUM
]

ALL_IDS = {row[0] for row in ROWS}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "transactions.db")
    database.initialize_database()

    connection = database.get_connection()
    try:
        connection.executemany(
            "INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (tid, customer, "MERCH1", timestamp, amount, "INR", method,
                 "PURCHASE", "IN", "DEV1", status)
                for tid, customer, timestamp, amount, method, status in ROWS
            ],
        )
        connection.commit()
    finally:
        connection.close()

    with TestClient(app) as test_client:
        yield test_client


def ids(client, **params):
    response = client.get("/api/transactions", params=params)
    assert response.status_code == 200, response.text
    return [row["transaction_id"] for row in response.json()]


# ---------------------------------------------------------------------------
# No filters
# ---------------------------------------------------------------------------


def test_no_filters_returns_everything_newest_first(client):
    assert ids(client) == [row[0] for row in reversed(ROWS)]


@pytest.mark.parametrize(
    "params",
    [
        {"search": ""},
        {"search": "   "},
        {"payment_method": ""},
        {"status": ""},
        {"search": "", "payment_method": "", "status": ""},
    ],
)
def test_blank_filters_are_ignored(client, params):
    assert set(ids(client, **params)) == ALL_IDS


# ---------------------------------------------------------------------------
# Search by transaction ID or customer ID
# ---------------------------------------------------------------------------


def test_search_by_exact_transaction_id(client):
    assert ids(client, search="TXN1003") == ["TXN1003"]


def test_search_by_partial_transaction_id(client):
    assert set(ids(client, search="TXN10")) == {
        "TXN1001", "TXN1002", "TXN1003", "TXN1004",
    }


def test_search_by_exact_customer_id(client):
    assert set(ids(client, search="CUST_B")) == {"TXN1003", "TXN1004"}


def test_search_by_partial_customer_id(client):
    # CUST_A is a prefix of CUST_AB, so both customers match.
    assert set(ids(client, search="CUST_A")) == {"TXN1001", "TXN1002", "PAY3001"}


def test_search_matches_either_transaction_id_or_customer_id(client):
    # "TXN" appears in six transaction IDs and in the customer ID TXN_USER.
    assert set(ids(client, search="TXN")) == ALL_IDS - {"PAY3001"}


def test_search_is_case_insensitive_and_trimmed(client):
    assert ids(client, search="txn1003") == ["TXN1003"]
    assert set(ids(client, search="  cust_b  ")) == {"TXN1003", "TXN1004"}


def test_search_does_not_match_other_fields(client):
    # MERCH1, IN, DEV1 and PURCHASE exist on every row but are not searched.
    for term in ("MERCH1", "DEV1", "PURCHASE"):
        assert ids(client, search=term) == []


def test_search_treats_wildcard_characters_literally(client):
    assert ids(client, search="%") == []
    assert set(ids(client, search="_")) == {
        "TXN1001", "TXN1002", "TXN1003", "TXN1004",
        "TXN2001", "TXN2002", "PAY3001", "PAY3002",
    }  # every customer ID contains a literal underscore
    assert ids(client, search="TXN100_") == []


def test_search_with_no_match_returns_empty_list(client):
    assert ids(client, search="DOES_NOT_EXIST") == []


def test_search_longer_than_limit_is_rejected(client):
    response = client.get("/api/transactions", params={"search": "x" * 101})
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Payment method
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method, expected",
    [
        ("UPI", {"TXN1001", "TXN1003", "TXN2002", "PAY3002"}),
        ("CARD", {"TXN1002", "TXN1004", "PAY3001"}),
        ("NETBANKING", {"TXN2001"}),
        ("WALLET", set()),
    ],
)
def test_filter_by_payment_method(client, method, expected):
    assert set(ids(client, payment_method=method)) == expected


def test_payment_method_is_case_insensitive_exact_match(client):
    assert set(ids(client, payment_method="upi")) == {
        "TXN1001", "TXN1003", "TXN2002", "PAY3002",
    }
    # Exact, not partial: "CAR" must not match CARD.
    assert ids(client, payment_method="CAR") == []


# ---------------------------------------------------------------------------
# Status and risk category
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, expected",
    [
        ("SUCCESS", {"TXN1001", "TXN1004", "TXN2001", "TXN2002", "PAY3001"}),
        ("FAILED", {"TXN1002", "TXN1003", "PAY3002"}),
        ("failed", {"TXN1002", "TXN1003", "PAY3002"}),
        ("PENDING", set()),
    ],
)
def test_filter_by_status(client, status, expected):
    assert set(ids(client, status=status)) == expected


@pytest.mark.parametrize(
    "category, expected",
    [
        ("LOW", {"TXN1001", "TXN2001", "PAY3001"}),
        ("MEDIUM", {"TXN1002", "TXN2002", "PAY3002"}),
        ("HIGH", {"TXN1004"}),
        ("CRITICAL", {"TXN1003"}),
    ],
)
def test_filter_by_risk_category(client, category, expected):
    assert set(ids(client, risk_category=category)) == expected


def test_invalid_risk_category_is_rejected(client):
    response = client.get("/api/transactions", params={"risk_category": "low"})
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Combined filters (all supplied filters must match)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"search": "CUST_B", "payment_method": "UPI"}, {"TXN1003"}),
        ({"search": "TXN10", "status": "FAILED"}, {"TXN1002", "TXN1003"}),
        ({"search": "CUST_C", "risk_category": "MEDIUM"}, {"TXN2002"}),
        ({"payment_method": "UPI", "status": "FAILED"}, {"TXN1003", "PAY3002"}),
        ({"payment_method": "CARD", "risk_category": "LOW"}, {"PAY3001"}),
        ({"status": "SUCCESS", "risk_category": "MEDIUM"}, {"TXN2002"}),
        (
            {"payment_method": "UPI", "status": "FAILED", "risk_category": "MEDIUM"},
            {"PAY3002"},
        ),
        (
            {
                "search": "cust_b",
                "payment_method": "upi",
                "status": "failed",
                "risk_category": "CRITICAL",
            },
            {"TXN1003"},
        ),
        # Each filter matches something, but no row satisfies all of them.
        ({"search": "CUST_C", "payment_method": "CARD"}, set()),
        ({"payment_method": "NETBANKING", "status": "FAILED"}, set()),
        (
            {"search": "TXN1003", "payment_method": "UPI", "risk_category": "LOW"},
            set(),
        ),
    ],
)
def test_combined_filters(client, params, expected):
    assert set(ids(client, **params)) == expected


def test_filtered_results_stay_newest_first(client):
    assert ids(client, payment_method="UPI") == [
        "PAY3002", "TXN2002", "TXN1003", "TXN1001",
    ]


def test_limit_applies_after_filtering(client):
    assert ids(client, payment_method="UPI", limit=2) == ["PAY3002", "TXN2002"]
    assert ids(client, search="CUST_B", status="FAILED", limit=1) == ["TXN1003"]


def test_filtering_does_not_change_risk_scores(client):
    unfiltered = {
        row["transaction_id"]: row
        for row in client.get("/api/transactions").json()
    }

    filtered = client.get(
        "/api/transactions",
        params={"search": "CUST", "payment_method": "UPI"},
    ).json()

    assert filtered
    for row in filtered:
        assert row == unfiltered[row["transaction_id"]]


def test_scores_use_full_dataset_even_when_partner_is_filtered_out(client):
    # Add a UPI/CARD pair 10 seconds apart: both get the rapid-repeat factor,
    # and the UPI row keeps it when the CARD row is filtered away.
    connection = database.get_connection()
    try:
        connection.executemany(
            "INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("R1", "CUST_R", "MERCH1", "2026-10-09 10:00:00", 10.0, "INR",
                 "UPI", "PURCHASE", "IN", "DEV1", "SUCCESS"),
                ("R2", "CUST_R", "MERCH1", "2026-10-09 10:00:10", 10.0, "INR",
                 "CARD", "PURCHASE", "IN", "DEV1", "SUCCESS"),
            ],
        )
        connection.commit()
    finally:
        connection.close()

    rows = client.get(
        "/api/transactions",
        params={"search": "CUST_R", "payment_method": "UPI"},
    ).json()

    assert [row["transaction_id"] for row in rows] == ["R1"]
    assert rows[0]["risk_score"] == 25
    assert [reason["code"] for reason in rows[0]["risk_reasons"]] == ["RAPID_REPEAT"]


# ---------------------------------------------------------------------------
# filter_transactions unit tests
# ---------------------------------------------------------------------------


def make(transaction_id, customer_id, method, status, category):
    return {
        "transaction_id": transaction_id,
        "customer_id": customer_id,
        "payment_method": method,
        "status": status,
        "risk_category": category,
    }


SAMPLE = [
    make("T1", "C1", "UPI", "SUCCESS", "LOW"),
    make("T2", "C1", "card", "failed", "MEDIUM"),
    make("T3", "C2", "UPI", "FAILED", "HIGH"),
]


def test_filter_transactions_without_filters_returns_all_in_order():
    assert filter_transactions(SAMPLE) == SAMPLE
    assert filter_transactions(SAMPLE, None, None, None, None) == SAMPLE


def test_filter_transactions_does_not_mutate_input():
    original = [dict(row) for row in SAMPLE]
    filter_transactions(SAMPLE, search="T1", payment_method="UPI")
    assert SAMPLE == original


def test_filter_transactions_handles_mixed_case_stored_values():
    assert filter_transactions(SAMPLE, payment_method="CARD") == [SAMPLE[1]]
    assert filter_transactions(SAMPLE, status="FAILED") == [SAMPLE[1], SAMPLE[2]]


def test_filter_transactions_combines_all_filters():
    assert filter_transactions(
        SAMPLE, search="c2", payment_method="upi", status="failed",
        risk_category="HIGH",
    ) == [SAMPLE[2]]
    assert filter_transactions(
        SAMPLE, search="c1", payment_method="upi", status="failed",
    ) == []


def test_filter_transactions_empty_input():
    assert filter_transactions([], search="x", payment_method="UPI") == []


# ---------------------------------------------------------------------------
# Existing dashboard features keep working
# ---------------------------------------------------------------------------


def test_stats_endpoint_unchanged(client):
    body = client.get("/api/stats").json()

    assert body["total_transactions"] == 8
    assert body["successful_transactions"] == 5
    assert body["failed_transactions"] == 3
    assert body["success_rate"] == 62.5
    assert body["failure_rate"] == 37.5
    assert body["total_amount"] == pytest.approx(140395.0)
    assert {
        row["payment_method"]: row["transaction_count"]
        for row in body["payment_methods"]
    } == {"UPI": 4, "CARD": 3, "NETBANKING": 1}


def test_stats_payment_methods_match_filter_results(client):
    # The dashboard builds its payment-method dropdown from /api/stats, so
    # every listed method must return exactly that many rows when filtered.
    for row in client.get("/api/stats").json()["payment_methods"]:
        matches = ids(client, payment_method=row["payment_method"])
        assert len(matches) == row["transaction_count"]


def test_risk_summary_and_suspicious_endpoints_unchanged(client):
    summary = client.get("/api/risk-summary").json()
    assert summary["total_transactions"] == 8
    assert summary["category_counts"] == {
        "LOW": 3, "MEDIUM": 3, "HIGH": 1, "CRITICAL": 1,
    }

    suspicious = client.get("/api/suspicious-transactions").json()
    assert {row["transaction_id"] for row in suspicious} == {
        "TXN1002", "TXN1003", "TXN1004", "TXN2002", "PAY3002",
    }


def test_transaction_response_shape_unchanged(client):
    row = client.get("/api/transactions", params={"search": "TXN1003"}).json()[0]

    assert set(row) == {
        "transaction_id", "customer_id", "merchant_id", "transaction_timestamp",
        "transaction_amount", "currency", "payment_method", "transaction_type",
        "country", "device_id", "status", "risk_score", "risk_category",
        "risk_reasons", "fraud_reasons", "risk_level",
    }


def test_dashboard_page_has_filter_controls(client):
    response = client.get("/dashboard")
    assert response.status_code == 200

    for element_id in (
        "search-filter", "method-filter", "status-filter", "risk-filter",
        "clear-filters", "transactions-table", "suspicious-table",
    ):
        assert f'id="{element_id}"' in response.text


def test_dashboard_script_sends_every_filter_parameter(client):
    response = client.get("/static/app.js")
    assert response.status_code == 200

    for parameter in ("search", "payment_method", "status", "risk_category"):
        assert f'params.set("{parameter}"' in response.text
