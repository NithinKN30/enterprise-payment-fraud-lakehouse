import math

import pytest

from backend.risk_scoring import (
    MIN_HISTORY_TRANSACTIONS,
    RAPID_REPEAT_MAX_POINTS,
    RISK_WEIGHTS,
    CustomerHistory,
    RiskFactor,
    assess_transaction,
    assess_transactions,
    calculate_risk_score,
    classify_risk,
    rapid_repeat_points,
)


def make_txn(
    transaction_id="T1",
    customer_id="CUST1",
    timestamp="2026-10-13 10:00:00",
    amount=100.0,
    status="SUCCESS",
    country="IN",
    device_id="DEV1",
):
    return {
        "transaction_id": transaction_id,
        "customer_id": customer_id,
        "transaction_timestamp": timestamp,
        "transaction_amount": amount,
        "status": status,
        "country": country,
        "device_id": device_id,
    }


def history_txns(count=3, amount=100.0, customer_id="CUST1", **overrides):
    """`count` spaced-out (non rapid-repeat) transactions on 2026-10-01.."""
    return [
        make_txn(
            transaction_id=f"H{i}",
            customer_id=customer_id,
            timestamp=f"2026-10-{i + 1:02d} 10:00:00",
            amount=amount,
            **overrides,
        )
        for i in range(count)
    ]


def codes(assessment):
    return [factor.code for factor in assessment.factors]


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "score, category",
    [
        (0, "LOW"),
        (24, "LOW"),
        (24.99, "LOW"),
        (25, "MEDIUM"),
        (49, "MEDIUM"),
        (50, "HIGH"),
        (74, "HIGH"),
        (75, "CRITICAL"),
        (100, "CRITICAL"),
    ],
)
def test_classify_risk_boundaries(score, category):
    assert classify_risk(score) == category


@pytest.mark.parametrize("score", [-1, -0.01, 100.01, 101, math.inf, math.nan])
def test_classify_risk_rejects_out_of_range(score):
    with pytest.raises(ValueError):
        classify_risk(score)


@pytest.mark.parametrize("score", [None, "50", True])
def test_classify_risk_rejects_non_numbers(score):
    with pytest.raises(TypeError):
        classify_risk(score)


# ---------------------------------------------------------------------------
# Score calculation
# ---------------------------------------------------------------------------


def test_score_is_sum_of_factor_points():
    factors = [RiskFactor("A", "a", 10), RiskFactor("B", "b", 15)]
    assert calculate_risk_score(factors) == 25


def test_score_with_no_factors_is_zero():
    assert calculate_risk_score([]) == 0


def test_score_is_capped_at_100():
    factors = [RiskFactor("A", "a", 70), RiskFactor("B", "b", 70)]
    assert calculate_risk_score(factors) == 100


def test_score_is_floored_at_0():
    assert calculate_risk_score([RiskFactor("A", "a", -10)]) == 0


@pytest.mark.parametrize(
    "count, points",
    [(0, 0), (1, 0), (2, 25), (3, 30), (4, 35), (5, 40), (50, RAPID_REPEAT_MAX_POINTS)],
)
def test_rapid_repeat_points_scale_with_burst_size(count, points):
    assert rapid_repeat_points(count) == points


@pytest.mark.parametrize(
    "amount, status, expected_score, expected_category",
    [
        (50, "SUCCESS", 0, "LOW"),
        (9999.99, "SUCCESS", 0, "LOW"),
        (10000, "SUCCESS", 35, "MEDIUM"),
        (49999.99, "SUCCESS", 35, "MEDIUM"),
        (50000, "SUCCESS", 65, "HIGH"),
        (75, "FAILED", 25, "MEDIUM"),
        (75, "failed", 25, "MEDIUM"),
        (20000, "FAILED", 60, "HIGH"),
        (60000, "FAILED", 90, "CRITICAL"),
    ],
)
def test_single_transaction_rule_scores(amount, status, expected_score, expected_category):
    assessment = assess_transaction(make_txn(amount=amount, status=status))

    assert assessment.score == expected_score
    assert assessment.category == expected_category


def test_reasons_include_points_and_match_existing_rule_text():
    assessment = assess_transaction(make_txn(amount=60000, status="FAILED"))

    assert [f.to_dict() for f in assessment.factors] == [
        {"code": "HIGH_VALUE", "description": "High-value transaction", "points": 35},
        {"code": "FAILED", "description": "Failed transaction", "points": 25},
        {"code": "VERY_HIGH_VALUE", "description": "Very high transaction amount", "points": 30},
    ]
    assert assessment.reasons == [
        "High-value transaction",
        "Failed transaction",
        "Very high transaction amount",
    ]


def test_score_always_equals_sum_of_reason_points_when_under_cap():
    assessment = assess_transaction(make_txn(amount=20000), rapid_repeat_count=3)

    assert assessment.score == sum(f.points for f in assessment.factors) == 65


def test_all_factors_combined_are_capped_at_100_and_critical():
    history = CustomerHistory()
    for txn in history_txns(5, amount=100.0):
        history.add(txn)

    assessment = assess_transaction(
        make_txn(amount=90000, status="FAILED", country="US", device_id="NEW"),
        rapid_repeat_count=6,
        history=history,
    )

    assert set(codes(assessment)) == set(RISK_WEIGHTS)
    assert sum(f.points for f in assessment.factors) > 100
    assert assessment.score == 100
    assert assessment.category == "CRITICAL"


def test_to_dict_shape():
    result = assess_transaction(make_txn(amount=10000)).to_dict()

    assert result == {
        "risk_score": 35,
        "risk_category": "MEDIUM",
        "risk_reasons": [
            {"code": "HIGH_VALUE", "description": "High-value transaction", "points": 35}
        ],
    }


# ---------------------------------------------------------------------------
# Batch scoring: rapid repeat
# ---------------------------------------------------------------------------


def test_batch_scores_rapid_repeat_burst():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:00:00"),
        make_txn("T2", timestamp="2026-10-13 10:00:20"),
        make_txn("T3", timestamp="2026-10-13 10:00:40"),
    ]

    results = assess_transactions(txns)

    for assessment in results:
        assert assessment.score == 30
        assert assessment.category == "MEDIUM"
        assert assessment.factors[0].code == "RAPID_REPEAT"
        assert "3 transactions within 60 seconds" in assessment.factors[0].description


def test_batch_respects_window_seconds():
    txns = [
        make_txn("T1", timestamp="2026-10-13 10:00:00"),
        make_txn("T2", timestamp="2026-10-13 10:02:00"),
    ]

    assert [a.score for a in assess_transactions(txns)] == [0, 0]
    assert [a.score for a in assess_transactions(txns, window_seconds=120)] == [25, 25]


def test_batch_returns_one_assessment_per_row_in_order():
    txns = [
        make_txn("T1", customer_id="A", amount=50),
        make_txn("T2", customer_id="B", status="FAILED"),
        make_txn("T3", customer_id="C", amount=60000),
    ]

    assert [a.score for a in assess_transactions(txns)] == [0, 25, 65]


def test_batch_empty_input():
    assert assess_transactions([]) == []


# ---------------------------------------------------------------------------
# Historical / unusual pattern checks
# ---------------------------------------------------------------------------


def test_no_history_checks_without_enough_history():
    # Two earlier transactions is below the minimum, so a big jump in amount,
    # a new country and a new device are not flagged.
    assert MIN_HISTORY_TRANSACTIONS == 3
    txns = history_txns(2) + [
        make_txn("NEW", timestamp="2026-10-20 10:00:00", amount=5000, country="US", device_id="X")
    ]

    assert assess_transactions(txns)[-1].factors == ()


def test_unusual_amount_flagged_with_enough_history():
    txns = history_txns(3, amount=100.0) + [
        make_txn("NEW", timestamp="2026-10-20 10:00:00", amount=5000)
    ]

    assessment = assess_transactions(txns)[-1]

    assert codes(assessment) == ["UNUSUAL_AMOUNT"]
    assert assessment.score == 25
    assert assessment.category == "MEDIUM"
    description = assessment.factors[0].description
    assert "50.0x" in description
    assert "100.00" in description
    assert "3 previous transactions" in description


def test_amount_at_three_times_average_is_not_unusual():
    txns = history_txns(3, amount=100.0) + [
        make_txn("NEW", timestamp="2026-10-20 10:00:00", amount=300)
    ]

    assert assess_transactions(txns)[-1].factors == ()


def test_unusual_amount_accounts_for_variable_history():
    # Mean 400, population std ~424 -> threshold ~1673, above 3x mean (1200).
    amounts = [100.0, 100.0, 1000.0]
    txns = [
        make_txn(f"H{i}", timestamp=f"2026-10-0{i + 1} 10:00:00", amount=a)
        for i, a in enumerate(amounts)
    ]

    below = txns + [make_txn("N1", timestamp="2026-10-20 10:00:00", amount=1500)]
    above = txns + [make_txn("N2", timestamp="2026-10-20 10:00:00", amount=1800)]

    assert assess_transactions(below)[-1].factors == ()
    assert codes(assess_transactions(above)[-1]) == ["UNUSUAL_AMOUNT"]


def test_new_country_and_device_flagged_with_history():
    txns = history_txns(3) + [
        make_txn("NEW", timestamp="2026-10-20 10:00:00", country="us", device_id="DEV9")
    ]

    assessment = assess_transactions(txns)[-1]

    assert codes(assessment) == ["NEW_COUNTRY", "NEW_DEVICE"]
    assert assessment.score == 25
    assert "US" in assessment.factors[0].description
    assert "previously seen: IN" in assessment.factors[0].description


def test_country_and_device_matching_is_case_and_space_insensitive():
    txns = history_txns(3) + [
        make_txn("NEW", timestamp="2026-10-20 10:00:00", country=" in ", device_id="dev1")
    ]

    assert assess_transactions(txns)[-1].factors == ()


def test_history_uses_only_earlier_transactions():
    # The large transaction comes first chronologically, so it has no
    # history; the later small ones are compared against it, not flagged.
    txns = [
        make_txn("BIG", timestamp="2026-10-01 10:00:00", amount=5000),
        *[
            make_txn(f"S{i}", timestamp=f"2026-10-1{i} 10:00:00", amount=100)
            for i in range(4)
        ],
    ]

    results = assess_transactions(list(reversed(txns)))  # input order irrelevant

    assert all(a.factors == () for a in results)


def test_history_is_per_customer():
    txns = history_txns(3, customer_id="OTHER") + [
        make_txn("NEW", customer_id="CUST1", timestamp="2026-10-20 10:00:00", amount=5000)
    ]

    assert assess_transactions(txns)[-1].factors == ()


def test_same_timestamp_transactions_are_not_each_others_history():
    txns = [
        make_txn(f"T{i}", timestamp="2026-10-13 10:00:00", amount=100) for i in range(3)
    ] + [make_txn("T3", timestamp="2026-10-13 10:00:00", amount=5000)]

    # All four share a timestamp: only the rapid-repeat rule applies.
    for assessment in assess_transactions(txns):
        assert codes(assessment) == ["RAPID_REPEAT"]


def test_zero_amount_history_does_not_flag_unusual_amount():
    txns = history_txns(3, amount=0.0) + [
        make_txn("NEW", timestamp="2026-10-20 10:00:00", amount=500)
    ]

    assert assess_transactions(txns)[-1].factors == ()


# ---------------------------------------------------------------------------
# Edge cases: malformed input
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("amount", [None, "", "abc", float("nan")])
def test_bad_amount_is_treated_as_zero(amount):
    assessment = assess_transaction(make_txn(amount=amount))

    assert assessment.score == 0
    assert assessment.category == "LOW"


def test_string_amount_is_parsed():
    assert assess_transaction(make_txn(amount="60000")).score == 65


def test_negative_amount_is_low_risk():
    assert assess_transaction(make_txn(amount=-50000)).score == 0


def test_missing_fields_do_not_crash():
    assessment = assess_transactions([{}])[0]

    assert assessment.score == 0
    assert assessment.category == "LOW"
    assert assessment.factors == ()


def test_missing_status_is_not_failed():
    assert assess_transaction({"transaction_amount": 10, "status": None}).score == 0


def test_rows_with_bad_timestamp_or_customer_are_scored_by_rules_only():
    txns = history_txns(3) + [
        make_txn("BAD_TS", timestamp="not-a-date", amount=60000, country="US"),
        make_txn("NO_CUST", customer_id=None, amount=60000, country="US"),
    ]

    results = assess_transactions(txns)

    assert codes(results[-2]) == ["HIGH_VALUE", "VERY_HIGH_VALUE"]
    assert codes(results[-1]) == ["HIGH_VALUE", "VERY_HIGH_VALUE"]


def test_missing_country_or_device_is_not_flagged_as_new():
    txns = history_txns(3) + [
        make_txn("NEW", timestamp="2026-10-20 10:00:00", country=None, device_id="")
    ]

    assert assess_transactions(txns)[-1].factors == ()


def test_every_score_is_within_range_and_category_matches():
    txns = [
        make_txn(f"T{i}", customer_id=f"C{i % 3}", timestamp=f"2026-10-13 10:00:{i:02d}",
                 amount=amount, status=status)
        for i, (amount, status) in enumerate(
            [(0, "SUCCESS"), (10000, "FAILED"), (99999, "FAILED"), (5, "PENDING"),
             (50000, "SUCCESS"), (1, "FAILED")] * 3
        )
    ]

    for assessment in assess_transactions(txns):
        assert 0 <= assessment.score <= 100
        assert isinstance(assessment.score, int)
        assert assessment.category == classify_risk(assessment.score)
