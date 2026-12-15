from backend.app import load_transactions_from_csv

count = load_transactions_from_csv()

print(f"Successfully imported {count} transactions.")
