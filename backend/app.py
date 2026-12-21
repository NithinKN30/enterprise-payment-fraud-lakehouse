import csv
from pathlib import Path
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from typing import Any, Literal

from fastapi import FastAPI, Query

from backend.fraud_rules import RAPID_REPEAT_WINDOW_SECONDS
from backend.risk_scoring import (
    MAX_SCORE,
    MIN_SCORE,
    RISK_CATEGORIES,
    RISK_CATEGORY_THRESHOLDS,
    assess_transactions,
)

from backend.database import get_connection, initialize_database
from backend.models import Transaction


BASE_DIR = Path(__file__).resolve().parent.parent
CSV_PATH = BASE_DIR / "datasets" / "raw" / "transactions.csv"

app = FastAPI(
    title="Payment Fraud Monitoring API",
    description="API for monitoring and analyzing payment transactions",
    version="1.0.0",
)
FRONTEND_DIR = BASE_DIR / "frontend"

app.mount(
    "/static",
    StaticFiles(directory=FRONTEND_DIR / "static"),
    name="static",
)
@app.get("/dashboard", include_in_schema=False)
def dashboard():
    return FileResponse(FRONTEND_DIR / "index.html")


def load_transactions_from_csv() -> int:
    initialize_database()

    connection = get_connection()
    loaded_count = 0

    try:
        with CSV_PATH.open("r", newline="", encoding="utf-8") as file:
            reader = csv.DictReader(file)

            for row in reader:
                transaction = Transaction.from_csv_row(row)

                connection.execute(
                    """
                    INSERT OR REPLACE INTO transactions
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        transaction.transaction_id,
                        transaction.customer_id,
                        transaction.merchant_id,
                        transaction.transaction_timestamp,
                        transaction.transaction_amount,
                        transaction.currency,
                        transaction.payment_method,
                        transaction.transaction_type,
                        transaction.country,
                        transaction.device_id,
                        transaction.status,
                    ),
                )

                loaded_count += 1

        connection.commit()

    finally:
        connection.close()

    return loaded_count


@app.on_event("startup")
def startup():
    initialize_database()


@app.get("/")
def home():
    return {
        "message": "Payment Fraud Monitoring API is running",
        "version": "1.0.0",
    }


RiskCategory = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]

WindowSeconds = Query(
    default=RAPID_REPEAT_WINDOW_SECONDS,
    ge=1,
    le=86400,
    description="Rapid-repeat window in seconds.",
)


def load_scored_transactions(window_seconds: int) -> list[dict[str, Any]]:
    """
    Load every transaction (newest first) with its risk assessment attached.
    All rows are scored together so rapid-repeat and customer-history checks
    see the full dataset, regardless of any later filtering.
    """

    connection = get_connection()

    try:
        rows = connection.execute(
            """
            SELECT *
            FROM transactions
            ORDER BY transaction_timestamp DESC
            """
        ).fetchall()
    finally:
        connection.close()

    transactions = [dict(row) for row in rows]

    for transaction, assessment in zip(
        transactions, assess_transactions(transactions, window_seconds)
    ):
        transaction.update(assessment.to_dict())
        transaction["fraud_reasons"] = assessment.reasons
        # Kept for backward compatibility; same value as risk_category.
        transaction["risk_level"] = assessment.category

    return transactions


def filter_transactions(
    transactions: list[dict[str, Any]],
    search: str | None = None,
    payment_method: str | None = None,
    status: str | None = None,
    risk_category: str | None = None,
) -> list[dict[str, Any]]:
    """
    Apply the dashboard filters to already-scored transactions. Every filter
    that is supplied must match (AND); blank or missing filters are ignored.

    - search: case-insensitive partial match on transaction_id or customer_id
    - payment_method / status: case-insensitive exact match
    - risk_category: exact match on the computed risk category
    """

    search_term = (search or "").strip().upper()
    method = (payment_method or "").strip().upper()
    wanted_status = (status or "").strip().upper()

    def matches(transaction: dict[str, Any]) -> bool:
        if search_term and not (
            search_term in str(transaction["transaction_id"]).upper()
            or search_term in str(transaction["customer_id"]).upper()
        ):
            return False

        if method and str(transaction["payment_method"]).upper() != method:
            return False

        if wanted_status and str(transaction["status"]).upper() != wanted_status:
            return False

        if risk_category and transaction["risk_category"] != risk_category:
            return False

        return True

    return [transaction for transaction in transactions if matches(transaction)]


@app.get("/api/transactions")
def get_transactions(
    search: str | None = Query(
        default=None,
        max_length=100,
        description="Partial, case-insensitive match on transaction ID or customer ID.",
    ),
    payment_method: str | None = Query(
        default=None,
        max_length=50,
        description="Payment method, e.g. UPI or CARD (case-insensitive).",
    ),
    status: str | None = None,
    risk_category: RiskCategory | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
    window_seconds: int = WindowSeconds,
):
    # Scoring runs on the full dataset first so filtering never changes a
    # transaction's risk score.
    transactions = filter_transactions(
        load_scored_transactions(window_seconds),
        search=search,
        payment_method=payment_method,
        status=status,
        risk_category=risk_category,
    )

    return transactions[:limit]


@app.get("/api/stats")
def get_stats():
    connection = get_connection()

    try:
        result = connection.execute(
            """
            SELECT
                COUNT(*) AS total_transactions,

                COALESCE(SUM(transaction_amount), 0)
                    AS total_amount,

                COALESCE(AVG(transaction_amount), 0)
                    AS average_amount,

                SUM(
                    CASE
                        WHEN UPPER(status) = 'SUCCESS'
                        THEN 1
                        ELSE 0
                    END
                ) AS successful_transactions,

                SUM(
                    CASE
                        WHEN UPPER(status) = 'FAILED'
                        THEN 1
                        ELSE 0
                    END
                ) AS failed_transactions

            FROM transactions
            """
        ).fetchone()

        total = result["total_transactions"] or 0
        successful = result["successful_transactions"] or 0
        failed = result["failed_transactions"] or 0

        success_rate = (
            (successful / total) * 100
            if total > 0
            else 0
        )

        failure_rate = (
            (failed / total) * 100
            if total > 0
            else 0
        )

        payment_methods = connection.execute(
            """
            SELECT
                payment_method,
                COUNT(*) AS transaction_count,
                COALESCE(SUM(transaction_amount), 0)
                    AS total_amount
            FROM transactions
            GROUP BY payment_method
            ORDER BY transaction_count DESC
            """
        ).fetchall()

        statuses = connection.execute(
            """
            SELECT
                UPPER(status) AS status,
                COUNT(*) AS transaction_count
            FROM transactions
            GROUP BY UPPER(status)
            """
        ).fetchall()

        return {
            "total_transactions": total,
            "total_amount": result["total_amount"] or 0,
            "average_amount": result["average_amount"] or 0,
            "successful_transactions": successful,
            "failed_transactions": failed,
            "success_rate": round(success_rate, 2),
            "failure_rate": round(failure_rate, 2),
            "payment_methods": [dict(row) for row in payment_methods],
            "statuses": [dict(row) for row in statuses],
        }

    finally:
        connection.close()
@app.get("/api/suspicious-transactions")
def get_suspicious_transactions(
    window_seconds: int = WindowSeconds,
):
    return [
        transaction
        for transaction in load_scored_transactions(window_seconds)
        if transaction["risk_reasons"]
    ]


@app.get("/api/risk-summary")
def get_risk_summary(
    window_seconds: int = WindowSeconds,
):
    transactions = load_scored_transactions(window_seconds)
    total = len(transactions)

    counts = {category: 0 for category in RISK_CATEGORIES}
    for transaction in transactions:
        counts[transaction["risk_category"]] += 1

    average_score = (
        sum(t["risk_score"] for t in transactions) / total if total else 0
    )

    upper_bounds = {}
    previous_lower = MAX_SCORE + 1
    for category, lower_bound in RISK_CATEGORY_THRESHOLDS:
        upper_bounds[category] = previous_lower - 1
        previous_lower = lower_bound

    return {
        "total_transactions": total,
        "average_risk_score": round(average_score, 2),
        "category_counts": counts,
        "categories": [
            {
                "category": category,
                "min_score": lower_bound,
                "max_score": upper_bounds[category],
            }
            for category, lower_bound in reversed(RISK_CATEGORY_THRESHOLDS)
        ],
        "score_range": {"min": MIN_SCORE, "max": MAX_SCORE},
    }
