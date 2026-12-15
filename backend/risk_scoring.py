"""
Numerical risk scoring for payment transactions.

Every transaction gets a score from 0 to 100, a category (LOW, MEDIUM, HIGH,
CRITICAL) and the list of factors that produced the score. Scores are built
on top of the rules in backend.fraud_rules (high value, very high value,
failed, rapid repeat) plus customer-history checks that only apply once a
customer has enough prior transactions to establish a baseline.
"""

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from backend.fraud_rules import (
    RAPID_REPEAT_WINDOW_SECONDS,
    REASON_FAILED,
    REASON_HIGH_VALUE,
    REASON_VERY_HIGH_VALUE,
    detect_fraud,
    parse_amount,
    parse_timestamp,
    rapid_repeat_counts_by_index,
    rapid_repeat_reason,
)


MIN_SCORE = 0
MAX_SCORE = 100

# Points contributed by each factor. Factors stack; the total is capped at
# MAX_SCORE. VERY_HIGH_VALUE is added on top of HIGH_VALUE, so a transaction
# of 50,000 or more gets 35 + 30 = 65 for amount alone.
RISK_WEIGHTS = {
    "HIGH_VALUE": 35,
    "VERY_HIGH_VALUE": 30,
    "FAILED": 25,
    "RAPID_REPEAT": 25,  # for a burst of 2; see RAPID_REPEAT_* below
    "UNUSUAL_AMOUNT": 25,
    "NEW_COUNTRY": 15,
    "NEW_DEVICE": 10,
}

# Each transaction beyond the second in a burst adds points, up to a cap.
RAPID_REPEAT_EXTRA_POINTS = 5
RAPID_REPEAT_MAX_POINTS = 40

# Lower bound (inclusive) of each category, highest first.
RISK_CATEGORY_THRESHOLDS = (
    ("CRITICAL", 75),
    ("HIGH", 50),
    ("MEDIUM", 25),
    ("LOW", 0),
)
RISK_CATEGORIES = tuple(name for name, _ in reversed(RISK_CATEGORY_THRESHOLDS))

# Historical pattern checks only run once a customer has at least this many
# earlier transactions; with less history there is no meaningful baseline.
MIN_HISTORY_TRANSACTIONS = 3

# An amount is unusual when it exceeds both of these relative to the
# customer's earlier transactions.
UNUSUAL_AMOUNT_MULTIPLIER = 3.0
UNUSUAL_AMOUNT_STD_DEVIATIONS = 3.0

# Maps the single-transaction rule reasons from fraud_rules to factor codes.
_RULE_REASON_CODES = {
    REASON_HIGH_VALUE: "HIGH_VALUE",
    REASON_FAILED: "FAILED",
    REASON_VERY_HIGH_VALUE: "VERY_HIGH_VALUE",
}


@dataclass(frozen=True)
class RiskFactor:
    code: str
    description: str
    points: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "description": self.description,
            "points": self.points,
        }


@dataclass(frozen=True)
class RiskAssessment:
    score: int
    category: str
    factors: tuple[RiskFactor, ...]

    @property
    def reasons(self) -> list[str]:
        return [factor.description for factor in self.factors]

    def to_dict(self) -> dict[str, Any]:
        return {
            "risk_score": self.score,
            "risk_category": self.category,
            "risk_reasons": [factor.to_dict() for factor in self.factors],
        }


@dataclass
class CustomerHistory:
    """Running baseline of a customer's earlier transactions."""

    count: int = 0
    amount_sum: float = 0.0
    amount_sum_squares: float = 0.0
    countries: set[str] = field(default_factory=set)
    devices: set[str] = field(default_factory=set)

    @property
    def mean_amount(self) -> float:
        return self.amount_sum / self.count if self.count else 0.0

    @property
    def std_amount(self) -> float:
        if not self.count:
            return 0.0
        variance = self.amount_sum_squares / self.count - self.mean_amount ** 2
        return math.sqrt(max(variance, 0.0))

    def add(self, transaction: dict[str, Any]) -> None:
        amount = parse_amount(transaction.get("transaction_amount"))
        self.count += 1
        self.amount_sum += amount
        self.amount_sum_squares += amount * amount

        country = _clean(transaction.get("country"))
        if country:
            self.countries.add(country)

        device = _clean(transaction.get("device_id"))
        if device:
            self.devices.add(device)


def _clean(value: Any) -> str:
    return str(value).strip().upper() if value is not None else ""


def classify_risk(score: float) -> str:
    """Map a score in [0, 100] to LOW, MEDIUM, HIGH or CRITICAL."""

    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise TypeError(f"Risk score must be a number, got {score!r}")

    if math.isnan(score) or not MIN_SCORE <= score <= MAX_SCORE:
        raise ValueError(
            f"Risk score must be between {MIN_SCORE} and {MAX_SCORE}, got {score}"
        )

    for category, lower_bound in RISK_CATEGORY_THRESHOLDS:
        if score >= lower_bound:
            return category

    raise AssertionError("unreachable")  # LOW covers everything >= 0


def calculate_risk_score(factors: list[RiskFactor] | tuple[RiskFactor, ...]) -> int:
    """Sum factor points, clamped to [0, 100]."""

    total = sum(factor.points for factor in factors)
    return max(MIN_SCORE, min(MAX_SCORE, total))


def rapid_repeat_points(count: int) -> int:
    """Points for a burst of `count` transactions (0 when count < 2)."""

    if count < 2:
        return 0

    points = RISK_WEIGHTS["RAPID_REPEAT"] + RAPID_REPEAT_EXTRA_POINTS * (count - 2)
    return min(points, RAPID_REPEAT_MAX_POINTS)


def rule_factors(transaction: dict[str, Any]) -> list[RiskFactor]:
    """Factors from the existing single-transaction fraud rules."""

    return [
        RiskFactor(
            code=_RULE_REASON_CODES[reason],
            description=reason,
            points=RISK_WEIGHTS[_RULE_REASON_CODES[reason]],
        )
        for reason in detect_fraud(transaction)
    ]


def history_factors(
    transaction: dict[str, Any],
    history: CustomerHistory | None,
) -> list[RiskFactor]:
    """
    Factors comparing a transaction with the customer's earlier activity.
    Returns nothing unless at least MIN_HISTORY_TRANSACTIONS are available.
    """

    if history is None or history.count < MIN_HISTORY_TRANSACTIONS:
        return []

    factors = []

    amount = parse_amount(transaction.get("transaction_amount"))
    mean = history.mean_amount
    threshold = max(
        mean * UNUSUAL_AMOUNT_MULTIPLIER,
        mean + UNUSUAL_AMOUNT_STD_DEVIATIONS * history.std_amount,
    )

    if mean > 0 and amount > threshold:
        factors.append(
            RiskFactor(
                code="UNUSUAL_AMOUNT",
                description=(
                    f"Unusual amount: {amount:,.2f} is {amount / mean:.1f}x the "
                    f"customer's average of {mean:,.2f} over "
                    f"{history.count} previous transactions"
                ),
                points=RISK_WEIGHTS["UNUSUAL_AMOUNT"],
            )
        )

    country = _clean(transaction.get("country"))
    if country and history.countries and country not in history.countries:
        factors.append(
            RiskFactor(
                code="NEW_COUNTRY",
                description=(
                    f"Unusual location: first transaction from {country} "
                    f"(previously seen: {', '.join(sorted(history.countries))})"
                ),
                points=RISK_WEIGHTS["NEW_COUNTRY"],
            )
        )

    device = _clean(transaction.get("device_id"))
    if device and history.devices and device not in history.devices:
        factors.append(
            RiskFactor(
                code="NEW_DEVICE",
                description=f"Unusual device: first transaction from device {device}",
                points=RISK_WEIGHTS["NEW_DEVICE"],
            )
        )

    return factors


def assess_transaction(
    transaction: dict[str, Any],
    rapid_repeat_count: int = 0,
    window_seconds: int = RAPID_REPEAT_WINDOW_SECONDS,
    history: CustomerHistory | None = None,
) -> RiskAssessment:
    """Score a single transaction given its burst size and customer history."""

    factors = rule_factors(transaction)

    if rapid_repeat_count > 1:
        factors.append(
            RiskFactor(
                code="RAPID_REPEAT",
                description=rapid_repeat_reason(
                    transaction.get("customer_id"),
                    rapid_repeat_count,
                    window_seconds,
                ),
                points=rapid_repeat_points(rapid_repeat_count),
            )
        )

    factors.extend(history_factors(transaction, history))

    score = calculate_risk_score(factors)

    return RiskAssessment(
        score=score,
        category=classify_risk(score),
        factors=tuple(factors),
    )


def _history_by_index(
    transactions: list[dict[str, Any]],
) -> dict[int, CustomerHistory]:
    """
    For each transaction with a customer_id and valid timestamp, snapshot
    the customer's history made up of strictly earlier transactions.
    Transactions sharing the exact same timestamp do not count as each
    other's history.
    """

    by_customer: dict[str, list[tuple[datetime, int]]] = {}

    for index, transaction in enumerate(transactions):
        customer_id = transaction.get("customer_id")
        timestamp = parse_timestamp(transaction.get("transaction_timestamp"))

        if not customer_id or timestamp is None:
            continue

        by_customer.setdefault(str(customer_id), []).append((timestamp, index))

    snapshots: dict[int, CustomerHistory] = {}

    for entries in by_customer.values():
        entries.sort(key=lambda entry: entry[0])
        history = CustomerHistory()
        position = 0

        while position < len(entries):
            # Group transactions with identical timestamps.
            group_end = position
            while (
                group_end < len(entries)
                and entries[group_end][0] == entries[position][0]
            ):
                group_end += 1

            group = entries[position:group_end]

            if history.count >= MIN_HISTORY_TRANSACTIONS:
                snapshot = CustomerHistory(
                    count=history.count,
                    amount_sum=history.amount_sum,
                    amount_sum_squares=history.amount_sum_squares,
                    countries=set(history.countries),
                    devices=set(history.devices),
                )
                for _, index in group:
                    snapshots[index] = snapshot

            for _, index in group:
                history.add(transactions[index])

            position = group_end

    return snapshots


def assess_transactions(
    transactions: list[dict[str, Any]],
    window_seconds: int = RAPID_REPEAT_WINDOW_SECONDS,
) -> list[RiskAssessment]:
    """
    Score every transaction. Returns one RiskAssessment per input row, in
    input order. The whole list is treated as the available history.
    """

    repeat_counts = rapid_repeat_counts_by_index(transactions, window_seconds)
    histories = _history_by_index(transactions)

    return [
        assess_transaction(
            transaction,
            rapid_repeat_count=repeat_counts.get(index, 0),
            window_seconds=window_seconds,
            history=histories.get(index),
        )
        for index, transaction in enumerate(transactions)
    ]
