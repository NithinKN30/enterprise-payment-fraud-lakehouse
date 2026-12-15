
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from typing import Any


RAPID_REPEAT_WINDOW_SECONDS = 60

HIGH_VALUE_THRESHOLD = 10000
VERY_HIGH_VALUE_THRESHOLD = 50000

REASON_HIGH_VALUE = "High-value transaction"
REASON_FAILED = "Failed transaction"
REASON_VERY_HIGH_VALUE = "Very high transaction amount"


def parse_amount(value: Any) -> float:
    """
    Convert a transaction amount to float. Missing, unparseable or NaN
    amounts are treated as 0 so a single bad row cannot break a batch.
    """

    try:
        amount = float(value)
    except (TypeError, ValueError):
        return 0.0

    if amount != amount:  # NaN
        return 0.0

    return amount


def detect_fraud(transaction: dict[str, Any]) -> list[str]:
    """
    Apply basic rule-based checks to a transaction.
    Returns a list of reasons why it may be suspicious.
    """

    reasons = []

    amount = parse_amount(transaction.get("transaction_amount", 0))
    status = str(transaction.get("status") or "").upper()

    # Rule 1: High-value transaction
    if amount >= HIGH_VALUE_THRESHOLD:
        reasons.append(REASON_HIGH_VALUE)

    # Rule 2: Failed transaction
    if status == "FAILED":
        reasons.append(REASON_FAILED)

    # Rule 3: Unusually large transaction
    if amount >= VERY_HIGH_VALUE_THRESHOLD:
        reasons.append(REASON_VERY_HIGH_VALUE)

    return reasons


def parse_timestamp(value: Any) -> datetime | None:
    """
    Parse a transaction timestamp. Returns None for missing, unparseable
    or timezone-aware values (aware and naive datetimes cannot be compared).
    """

    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None

    if parsed.tzinfo is not None:
        return None

    return parsed


def rapid_repeat_counts_by_index(
    transactions: list[dict[str, Any]],
    window_seconds: int = RAPID_REPEAT_WINDOW_SECONDS,
) -> dict[int, int]:
    """
    Core of the rapid-repeat rule. Returns a mapping of list position ->
    number of that customer's transactions within +/- window_seconds
    (including itself). Only positions with a count above 1 are returned.
    Rows are tracked by position rather than by transaction_id.
    Rows with a missing customer_id or unparseable timestamp are skipped.
    """

    window = timedelta(seconds=window_seconds)

    # customer_id -> list of (timestamp, position in `transactions`)
    by_customer: dict[str, list[tuple[datetime, int]]] = {}

    for index, transaction in enumerate(transactions):
        customer_id = transaction.get("customer_id")

        if not customer_id:
            continue

        timestamp = parse_timestamp(transaction.get("transaction_timestamp"))

        if timestamp is None:
            continue

        by_customer.setdefault(str(customer_id), []).append((timestamp, index))

    results: dict[int, int] = {}

    for entries in by_customer.values():
        entries.sort(key=lambda entry: entry[0])
        times = [timestamp for timestamp, _ in entries]

        for timestamp, index in entries:
            # Two binary searches give the number of this customer's
            # transactions in [timestamp - window, timestamp + window].
            left = bisect_left(times, timestamp - window)
            right = bisect_right(times, timestamp + window)
            count = right - left

            if count > 1:
                results[index] = count

    return results


def rapid_repeat_reason(customer_id: Any, count: int, window_seconds: int) -> str:
    return (
        f"Rapid repeat transactions: customer {customer_id} "
        f"made {count} transactions within {window_seconds} seconds"
    )


def _rapid_repeat_reasons_by_index(
    transactions: list[dict[str, Any]],
    window_seconds: int,
) -> dict[int, str]:
    return {
        index: rapid_repeat_reason(
            transactions[index].get("customer_id"), count, window_seconds
        )
        for index, count in rapid_repeat_counts_by_index(
            transactions, window_seconds
        ).items()
    }


def detect_rapid_repeat_transactions(
    transactions: list[dict[str, Any]],
    window_seconds: int = RAPID_REPEAT_WINDOW_SECONDS,
) -> dict[str, list[str]]:
    """
    Flag transactions where the same customer made more than one transaction
    within `window_seconds` of each other (inclusive, |dt| <= window).

    Every transaction in such a burst is flagged, not only the later ones.
    Rows with a missing customer_id or unparseable timestamp are skipped.

    Returns a mapping of transaction_id -> list of reasons. Only flagged
    transactions that have a transaction_id appear in the mapping; use
    detect_fraud_batch for results that cover every row.
    """

    results: dict[str, list[str]] = {}

    for index, reason in _rapid_repeat_reasons_by_index(
        transactions, window_seconds
    ).items():
        transaction_id = transactions[index].get("transaction_id")

        if transaction_id:
            results[str(transaction_id)] = [reason]

    return results


def detect_fraud_batch(
    transactions: list[dict[str, Any]],
    window_seconds: int = RAPID_REPEAT_WINDOW_SECONDS,
) -> list[list[str]]:
    """
    Run all rules over a list of transactions.

    Returns one list of reasons per input transaction, in the same order as
    the input (an empty list means the transaction is not suspicious).
    Results are matched by position, not by transaction_id, so every row is
    checked by the original single-transaction rules exactly as detect_fraud
    would check it, even if its transaction_id is empty, missing or repeated.
    Single-transaction reasons come first, then the rapid-repeat reason.
    """

    rapid_repeat = _rapid_repeat_reasons_by_index(transactions, window_seconds)

    results: list[list[str]] = []

    for index, transaction in enumerate(transactions):
        reasons = detect_fraud(transaction)

        if index in rapid_repeat:
            reasons.append(rapid_repeat[index])

        results.append(reasons)

    return results
