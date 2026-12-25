
from datetime import datetime, timezone
from pathlib import Path

from pyspark.sql import SparkSession
from pyspark.sql.functions import (
    col,
    current_timestamp,
    input_file_name,
    lit,
    trim,
)
from pyspark.sql.types import (
    StructType,
    StructField,
    StringType,
    DoubleType,
    TimestampType,
)
from delta import configure_spark_with_delta_pip
from delta.tables import DeltaTable

PROJECT_ROOT = Path(__file__).resolve().parents[2]

SOURCE_PATH = PROJECT_ROOT / "datasets" / "raw" / "transactions.csv"
BRONZE_PATH = PROJECT_ROOT / "datasets" / "delta" / "bronze" / "transactions"


TRANSACTION_SCHEMA = StructType([
    StructField("transaction_id", StringType(), False),
    StructField("customer_id", StringType(), True),
    StructField("merchant_id", StringType(), True),
    StructField("transaction_timestamp", TimestampType(), True),
    StructField("transaction_amount", DoubleType(), True),
    StructField("currency", StringType(), True),
    StructField("payment_method", StringType(), True),
    StructField("transaction_type", StringType(), True),
    StructField("country", StringType(), True),
    StructField("device_id", StringType(), True),
    StructField("status", StringType(), True),
])


def create_spark_session():
    builder = (
        SparkSession.builder
        .appName("PayGuard-Bronze-Ingestion")
        .master("local[2]")
        .config(
            "spark.sql.extensions",
            "io.delta.sql.DeltaSparkSessionExtension"
        )
        .config(
            "spark.sql.catalog.spark_catalog",
            "org.apache.spark.sql.delta.catalog.DeltaCatalog"
        )
    )

    return configure_spark_with_delta_pip(builder).getOrCreate()

def validate_bronze_data(bronze_df):
    invalid_ids = bronze_df.filter(
        col("transaction_id").isNull()
        | (trim(col("transaction_id")) == "")
    )

    if invalid_ids.limit(1).count() > 0:
        raise ValueError(
            "Missing or blank transaction_id values found in source CSV"
        )

    duplicate_ids = (
        bronze_df
        .groupBy("transaction_id")
        .count()
        .filter("count > 1")
    )

    if duplicate_ids.limit(1).count() > 0:
        raise ValueError(
            "Duplicate transaction_id values found in source CSV"
        )

    return True

def ingest_transactions():
    if not SOURCE_PATH.exists():
        raise FileNotFoundError(f"Source CSV not found: {SOURCE_PATH}")

    spark = create_spark_session()

    try:
        raw_df = (
            spark.read
            .format("csv")
            .option("header", "true")
            .option("mode", "FAILFAST")
            .schema(TRANSACTION_SCHEMA)
            .load(str(SOURCE_PATH))
        )

        bronze_df = (
            raw_df
            .withColumn("_source_file", input_file_name())
            .withColumn("_ingested_at", current_timestamp())
            .withColumn("_ingestion_date", lit(
                datetime.now(timezone.utc).date().isoformat()
            ))
        )
        validate_bronze_data(bronze_df)
        print("Bronze data-quality validation passed")

        if not DeltaTable.isDeltaTable(spark, str(BRONZE_PATH)):
            (
                bronze_df.write
                .format("delta")
                .mode("overwrite")
                .save(str(BRONZE_PATH))
            )
            print("Created new Bronze Delta table")

        else:
            delta_table = DeltaTable.forPath(spark, str(BRONZE_PATH))

            (
                delta_table.alias("target")
                .merge(
                    bronze_df.alias("source"),
                    "target.transaction_id = source.transaction_id"
                )
                .whenNotMatchedInsertAll()
                .execute()
            )

            print("Bronze Delta table updated using MERGE")

        record_count = bronze_df.count()

        print(f"Bronze ingestion successful: {record_count} records")
        print(f"Bronze Delta location: {BRONZE_PATH}")

        bronze_df.show(truncate=False)

    finally:
        spark.stop()


if __name__ == "__main__":
    ingest_transactions()
