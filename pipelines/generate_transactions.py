import csv
import math
import random
import argparse
from pathlib import Path
from datetime import datetime, timedelta


FIELDNAMES = [
    "transaction_id",
    "customer_id",
    "merchant_id",
    "transaction_timestamp",
    "transaction_amount",
    "currency",
    "payment_method",
    "transaction_type",
    "country",
    "device_id",
    "status",
]


def generate_customers(customer_count):
    customers = []

    for number in range(1, customer_count + 1):
        customers.append({
            "customer_id": f"CUST{number:04d}",
            "device_id": f"DEV{number:04d}",
            "average_spending": random.uniform(500, 5000),
            "country": "IN",
        })

    return customers

def generate_normal_transaction(customer, transaction_number, timestamp):
    payment_methods = ["UPI", "CARD", "NET_BANKING", "WALLET"]
    transaction_types = ["PURCHASE", "TRANSFER", "BILL_PAYMENT"]

    sigma = 0.35

    mu = math.log(customer["average_spending"]) - (sigma ** 2 / 2)

    amount = round(
        random.lognormvariate(mu=mu, sigma=sigma),
        2
)
    

    return {
        "transaction_id": f"TXN{transaction_number:08d}",
        "customer_id": customer["customer_id"],
        "merchant_id": f"MERCH{random.randint(1, 100):04d}",
        "transaction_timestamp": timestamp.strftime("%Y-%m-%d %H:%M:%S"),
        "transaction_amount": amount,
        "currency": "INR",
        "payment_method": random.choice(payment_methods),
        "transaction_type": random.choice(transaction_types),
        "country": customer["country"],
        "device_id": customer["device_id"],
        "status": random.choices(
            ["SUCCESS", "FAILED"],
            weights=[95, 5]
        )[0],
    }
def generate_anomalous_transaction(customer, transaction_number, timestamp):
    scenario = random.choice([
        "HIGH_VALUE",
        "UNUSUAL_COUNTRY",
        "NEW_DEVICE",
        "FAILED_TRANSACTION",
    ])

    transaction = generate_normal_transaction(
        customer,
        transaction_number,
        timestamp
    )

    if scenario == "HIGH_VALUE":
        transaction["transaction_amount"] = round(
            customer["average_spending"] * random.uniform(8, 15),
            2
        )

    elif scenario == "UNUSUAL_COUNTRY":
        transaction["country"] = random.choice(["US", "GB", "AE", "SG"])

    elif scenario == "NEW_DEVICE":
        transaction["device_id"] = f"NEWDEV{transaction_number:06d}"

    elif scenario == "FAILED_TRANSACTION":
        transaction["status"] = "FAILED"

    elif scenario == "RAPID_REPEAT":
        transaction["transaction_timestamp"] = (
            timestamp + timedelta(seconds=30)
        ).strftime("%Y-%m-%d %H:%M:%S")

    return transaction, scenario
def generate_dataset(
    transaction_count,
    customer_count,
    history_days,
    anomaly_rate,
    seed
):
    random.seed(seed)

    customers = generate_customers(customer_count)

    transactions = []
    labels = []

    start_time = datetime.now() - timedelta(days=history_days)

    anomaly_count = int(transaction_count * anomaly_rate)

    rapid_repeat_count = anomaly_count // 5
    other_anomaly_count = anomaly_count - (rapid_repeat_count * 2)

    if rapid_repeat_count * 2 + other_anomaly_count > transaction_count:
        raise ValueError("Anomaly count exceeds available transaction capacity")

    anomaly_scenarios = (
        ["RAPID_REPEAT"] * rapid_repeat_count
        + [
            random.choice([
                "HIGH_VALUE",
                "UNUSUAL_COUNTRY",
                "NEW_DEVICE",
                "FAILED_TRANSACTION",
            ])
            for _ in range(other_anomaly_count)
        ]
    )

    random.shuffle(anomaly_scenarios)

    transaction_number = 1

    for scenario in anomaly_scenarios:
        customer = random.choice(customers)

        timestamp = start_time + timedelta(
            seconds=random.randint(0, history_days * 86400)
        )

        if scenario == "RAPID_REPEAT":
            first_transaction = generate_normal_transaction(
                customer,
                transaction_number,
                timestamp
            )

            transactions.append(first_transaction)

            labels.append({
                "transaction_id": first_transaction["transaction_id"],
                "is_anomaly": True,
                "scenario": "RAPID_REPEAT",
            })

            transaction_number += 1

            second_transaction = generate_normal_transaction(
                customer,
                transaction_number,
                timestamp + timedelta(seconds=30)
            )

            transactions.append(second_transaction)

            labels.append({
                "transaction_id": second_transaction["transaction_id"],
                "is_anomaly": True,
                "scenario": "RAPID_REPEAT",
            })

            transaction_number += 1

        else:
            transaction, actual_scenario = generate_anomalous_transaction(
                customer,
                transaction_number,
                timestamp
            )

            transactions.append(transaction)

            labels.append({
                "transaction_id": transaction["transaction_id"],
                "is_anomaly": True,
                "scenario": actual_scenario,
            })

            transaction_number += 1

    while transaction_number <= transaction_count:
        customer = random.choice(customers)

        timestamp = start_time + timedelta(
            seconds=random.randint(0, history_days * 86400)
        )

        transaction = generate_normal_transaction(
            customer,
            transaction_number,
            timestamp
        )

        transactions.append(transaction)

        labels.append({
            "transaction_id": transaction["transaction_id"],
            "is_anomaly": False,
            "scenario": "NORMAL",
        })

        transaction_number += 1

    transactions.sort(key=lambda row: row["transaction_timestamp"])

    return transactions, labels
def write_csv(output_path, fieldnames, records):
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)
def main():
    parser = argparse.ArgumentParser(
        description="Generate synthetic payment transactions for PayGuard"
    )

    parser.add_argument("--transactions", type=int, default=10000)
    parser.add_argument("--customers", type=int, default=500)
    parser.add_argument("--history-days", type=int, default=90)
    parser.add_argument("--anomaly-rate", type=float, default=0.02)
    parser.add_argument("--seed", type=int, default=42)

    args = parser.parse_args()

    if args.transactions <= 0:
        parser.error("--transactions must be greater than zero")

    if args.customers <= 0:
        parser.error("--customers must be greater than zero")

    if args.history_days <= 0:
        parser.error("--history-days must be greater than zero")

    if not 0 <= args.anomaly_rate <= 1:
        parser.error("--anomaly-rate must be between 0 and 1")

    transactions, labels = generate_dataset(
        transaction_count=args.transactions,
        customer_count=args.customers,
        history_days=args.history_days,
        anomaly_rate=args.anomaly_rate,
        seed=args.seed
    )

    output_directory = Path("datasets/raw")

    write_csv(
        output_directory / "synthetic_transactions.csv",
        FIELDNAMES,
        transactions
    )

    write_csv(
        output_directory / "synthetic_transaction_labels.csv",
        ["transaction_id", "is_anomaly", "scenario"],
        labels
    )

    print(f"Generated transactions: {len(transactions)}")
    print(f"Generated anomaly labels: {len(labels)}")
    print(f"Anomaly count: {sum(label['is_anomaly'] for label in labels)}")
    print(f"Output directory: {output_directory}")


if __name__ == "__main__":
    main()