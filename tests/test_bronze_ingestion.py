import pytest

from pyspark.sql import SparkSession
from pyspark.sql.types import StructType, StructField, StringType, DoubleType
from pipelines.bronze.ingest_transactions import validate_bronze_data


@pytest.fixture(scope="module")
def spark():
    session = (
        SparkSession.builder
        .appName("PayGuard-Bronze-Tests")
        .master("local[2]")
        .getOrCreate()
    )

    yield session
    session.stop()


@pytest.fixture
def valid_transactions(spark):
    data = [
        ("TXN001", "CUST001", 1500.0),
        ("TXN002", "CUST002", 4999.0),
    ]

    return spark.createDataFrame(
        data,
        ["transaction_id", "customer_id", "transaction_amount"]
    )


def test_valid_transaction_ids_pass(valid_transactions):
    assert validate_bronze_data(valid_transactions) is True


def test_null_transaction_id_fails(spark):
    data = [(None, "CUST001", 1500.0)]

    schema = StructType([
        StructField("transaction_id", StringType(), True),
        StructField("customer_id", StringType(), True),
        StructField("transaction_amount", DoubleType(), True),
    ])

    df = spark.createDataFrame(data, schema)

    with pytest.raises(ValueError, match="Missing or blank"):
        validate_bronze_data(df)


def test_blank_transaction_id_fails(spark):
    data = [("   ", "CUST001", 1500.0)]

    df = spark.createDataFrame(
        data,
        ["transaction_id", "customer_id", "transaction_amount"]
    )

    with pytest.raises(ValueError, match="Missing or blank"):
        validate_bronze_data(df)


def test_duplicate_transaction_ids_fail(spark):
    data = [
        ("TXN001", "CUST001", 1500.0),
        ("TXN001", "CUST002", 2500.0),
    ]

    df = spark.createDataFrame(
        data,
        ["transaction_id", "customer_id", "transaction_amount"]
    )

    with pytest.raises(ValueError, match="Duplicate transaction_id"):
        validate_bronze_data(df)
