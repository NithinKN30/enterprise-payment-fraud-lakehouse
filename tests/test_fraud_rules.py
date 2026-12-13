from backend.fraud_rules import (
    RAPID_REPEAT_WINDOW_SECONDS,
    detect_fraud,
    detect_fraud_batch,
    detect_rapid_repeat_transactions,
)


def make_txn(
    transaction_id,
    customer_id="CUST1001",
    timestamp="2026-10-13 10:15:30",
    amount=100.0,
    status="SUCCESS",
):
    return {
        "transaction_id": transaction_id,
        "customer_id": customer_id,
        "transaction_timestamp": timestamp,
        "transaction_amount": amount,
        "status": status,
    }


# ---------------------------------------------------------------------------
# Existing single-transaction rules
# ---------------------------------------------------------------------------


def test_high_value_transaction_is_flagged():
    assert detect_fraud({"transaction_amount": 10000, "status": "SUCCESS"}) == [
        "High-value transaction"
    ]


def test_very_high_transaction_yields_both_amount_reasons():
    reasons = detect_fraud({"transaction_amount": 50000, "status": "SUCCESS"})

    assert "High-value transaction" in reasons
    assert "Very high transaction amount" in reasons


def test_failed_status_is_flagged_case_insensitively():
    assert detect_fraud({"transaction_amount": 1, "status": "failed"}) == [
        "Failed transaction"
    ]
    assert detect_fraud({"transaction_amount": 1, "status": "Failed"}) == [
        "Failed transaction"
    ]


def test_clean_transaction_has_no_reasons():
    assert detect_fraud({"transaction_amount": 50, "status": "SUCCESS"}) == []


def test_amount_just_below_threshold_is_not_flagged():
    assert detect_fraud({"transaction_amount": 9999.99, "status": "SUCCESS"}) == []


# ---------------------------------------------------------------------------
# Rapid repeat rule
# ---------------------------------------------------------------------------


def test_default_window_is_60_seconds():
    assert RAPID_REPEAT_WINDOW_SECONDS == 60


def test_two_transactions_30_seconds_apart_are_both_flagged():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:15:00"),
        make_txn("T2", timestamp="2026-10-13 10:15:30"),
    ]

    result = detect_rapid_repeat_transactions(txns)

    assert set(result) == {"T1", "T2"}
    reason = result["T1"][0]
    assert "CUST1001" in reason
    assert "60 seconds" in reason
    assert "2 transactions" in reason


def test_exactly_window_apart_is_flagged():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:15:00"),
        make_txn("T2", timestamp="2026-10-13 10:16:00"),
    ]

    result = detect_rapid_repeat_transactions(txns)

    assert set(result) == {"T1", "T2"}


def test_61_seconds_apart_is_not_flagged():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:15:00"),
        make_txn("T2", timestamp="2026-10-13 10:16:01"),
    ]

    assert detect_rapid_repeat_transactions(txns) == {}


def test_different_customers_within_window_are_not_flagged():
    txns = [
        make_txn("T1", customer_id="CUST1", timestamp="2026-10-13 10:15:00"),
        make_txn("T2", customer_id="CUST2", timestamp="2026-10-13 10:15:10"),
    ]

    assert detect_rapid_repeat_transactions(txns) == {}


def test_three_transactions_in_burst_report_count_of_three():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:15:00"),
        make_txn("T2", timestamp="2026-10-13 10:15:20"),
        make_txn("T3", timestamp="2026-10-13 10:15:40"),
    ]

    result = detect_rapid_repeat_transactions(txns)

    assert set(result) == {"T1", "T2", "T3"}
    for transaction_id in ("T1", "T2", "T3"):
        assert "3 transactions" in result[transaction_id][0]


def test_custom_window_seconds_changes_outcome():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:15:00"),
        make_txn("T2", timestamp="2026-10-13 10:17:00"),
    ]

    assert detect_rapid_repeat_transactions(txns) == {}

    result = detect_rapid_repeat_transactions(txns, window_seconds=120)

    assert set(result) == {"T1", "T2"}
    assert "120 seconds" in result["T1"][0]


def test_unsorted_input_is_handled():
    txns = [
        make_txn("T3", timestamp="2026-10-13 10:15:40"),
        make_txn("T1", timestamp="2026-10-13 10:15:00"),
        make_txn("T2", timestamp="2026-10-13 10:15:20"),
    ]

    result = detect_rapid_repeat_transactions(txns)

    assert set(result) == {"T1", "T2", "T3"}
    assert "3 transactions" in result["T1"][0]


def test_bad_timestamp_is_skipped_without_crash():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:15:00"),
        make_txn("T2", timestamp="not-a-date"),
        make_txn("T3", timestamp=None),
        make_txn("T4", timestamp="2026-10-13 10:15:30"),
    ]

    result = detect_rapid_repeat_transactions(txns)

    assert set(result) == {"T1", "T4"}
    assert "2 transactions" in result["T1"][0]


def test_missing_customer_id_is_skipped():
    txns = [
        make_txn("T1", customer_id=None, timestamp="2026-10-13 10:15:00"),
        make_txn("T2", customer_id=None, timestamp="2026-10-13 10:15:10"),
    ]

    assert detect_rapid_repeat_transactions(txns) == {}


def test_batch_combines_single_and_rapid_repeat_reasons():
    txns = [
        make_txn("T1", amount=20000, timestamp="2026-10-13 10:15:00"),
        make_txn("T2", amount=20000, timestamp="2026-10-13 10:15:30"),
        make_txn("T3", amount=50, timestamp="2026-10-13 12:00:00"),
    ]

    result = detect_fraud_batch(txns)

    assert len(result) == 3
    for reasons in result[:2]:
        assert reasons[0] == "High-value transaction"
        assert reasons[1].startswith("Rapid repeat transactions")
    assert result[2] == []


def test_batch_respects_window_seconds():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:15:00"),
        make_txn("T2", timestamp="2026-10-13 10:17:00"),
    ]

    assert detect_fraud_batch(txns) == [[], []]
    wide = detect_fraud_batch(txns, window_seconds=300)
    assert all(
        len(reasons) == 1 and reasons[0].startswith("Rapid repeat transactions")
        for reasons in wide
    )


def test_batch_returns_one_entry_per_transaction_in_input_order():
    txns = [
        make_txn("T1", amount=50, timestamp="2026-10-13 09:00:00"),
        make_txn("T2", status="FAILED", timestamp="2026-10-13 11:00:00"),
        make_txn("T3", amount=60000, timestamp="2026-10-13 13:00:00"),
    ]

    assert detect_fraud_batch(txns) == [
        [],
        ["Failed transaction"],
        ["High-value transaction", "Very high transaction amount"],
    ]


def test_batch_matches_detect_fraud_for_every_row():
    txns = [
        make_txn("T1", amount=amount, status=status, timestamp=f"2026-10-13 1{i}:00:00")
        for i, (amount, status) in enumerate(
            [(9999.99, "SUCCESS"), (10000, "failed"), (50000, "FAILED"), (5, "PENDING")]
        )
    ]

    assert detect_fraud_batch(txns) == [detect_fraud(t) for t in txns]


def test_batch_still_applies_original_rules_when_transaction_id_is_empty():
    # Regression: rows were previously keyed by transaction_id, so a row
    # with an empty or missing id silently lost its original fraud reasons.
    txns = [
        make_txn("", amount=20000, status="FAILED", timestamp="2026-10-13 09:00:00"),
        make_txn(None, amount=60000, timestamp="2026-10-13 12:00:00"),
    ]

    assert detect_fraud_batch(txns) == [
        ["High-value transaction", "Failed transaction"],
        ["High-value transaction", "Very high transaction amount"],
    ]


def test_batch_flags_rapid_repeat_even_without_transaction_ids():
    txns = [
        make_txn("", timestamp="2026-10-13 10:15:00"),
        make_txn("", timestamp="2026-10-13 10:15:20"),
    ]

    result = detect_fraud_batch(txns)

    assert len(result) == 2
    for reasons in result:
        assert reasons == [
            "Rapid repeat transactions: customer CUST1001 made 2 transactions within 60 seconds"
        ]


def test_rapid_repeat_counts_rows_without_ids_but_only_returns_rows_with_ids():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:15:00"),
        make_txn("", timestamp="2026-10-13 10:15:20"),
    ]

    result = detect_rapid_repeat_transactions(txns)

    assert set(result) == {"T1"}
    assert "2 transactions" in result["T1"][0]
