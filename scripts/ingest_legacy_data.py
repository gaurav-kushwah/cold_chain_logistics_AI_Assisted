from pathlib import Path
import argparse
import pandas as pd
import urllib
import os
from sqlalchemy import create_engine
from dotenv import load_dotenv

script_dir = Path(__file__).resolve().parent
project_root = script_dir.parent

load_dotenv(project_root / ".env")

data_path = project_root / "data" / "raw" / "dynamic_supply_chain_logistics_dataset.csv"


def parse_bool_env(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized not in {"true", "false"}:
        raise ValueError(f"{name} must be 'true' or 'false'.")
    return normalized == "true"


def get_connection_settings(target):
    if target == "aws":
        host = os.getenv("AWS_SQL_SERVER_HOST")
        database = os.getenv("AWS_SQL_DATABASE")
        user = os.getenv("AWS_SQL_ADMIN_USER")
        password = os.getenv("AWS_SQL_ADMIN_PASSWORD")
        if not host or not database or not user or not password:
            raise RuntimeError(
                "Set AWS_SQL_SERVER_HOST, AWS_SQL_DATABASE, AWS_SQL_ADMIN_USER, "
                "and AWS_SQL_ADMIN_PASSWORD in the project .env file."
            )
        return {
            "host": host,
            "port": os.getenv("AWS_SQL_SERVER_PORT", "1433"),
            "database": database,
            "user": user,
            "password": password,
            "encrypt": parse_bool_env("AWS_SQL_ENCRYPT", True),
            "trust_server_certificate": parse_bool_env(
                "AWS_SQL_TRUST_SERVER_CERTIFICATE", False
            ),
        }

    password = os.getenv("SQL_ADMIN_PASSWORD") or os.getenv("MSSQL_SA_PASSWORD")
    if not password:
        raise RuntimeError(
            "Set SQL_ADMIN_PASSWORD or MSSQL_SA_PASSWORD in the project .env file."
        )
    return {
        "host": os.getenv("SQL_SERVER_HOST", "localhost"),
        "port": os.getenv("SQL_SERVER_PORT", "1433"),
        "database": os.getenv("SQL_DATABASE", "master"),
        "user": os.getenv("SQL_ADMIN_USER", "sa"),
        "password": password,
        "encrypt": parse_bool_env("SQL_ENCRYPT", False),
        "trust_server_certificate": parse_bool_env(
            "SQL_TRUST_SERVER_CERTIFICATE", True
        ),
    }


parser = argparse.ArgumentParser(description="Ingest the legacy logistics dataset.")
parser.add_argument(
    "--target",
    choices=("local", "aws"),
    default="local",
    help="SQL Server target to ingest into (default: local).",
)
args = parser.parse_args()
connection_settings = get_connection_settings(args.target)

# 1. Load the raw dataset
print(f"Loading CSV from {data_path}...")
df = pd.read_csv(data_path)

# 2. Map clean columns to a messy 2000s legacy enterprise schema
legacy_mapping = {
    'timestamp': 'TS_UTC',
    'vehicle_gps_latitude': 'V_LAT',
    'vehicle_gps_longitude': 'V_LON',
    'iot_temperature': 'IOT_TEMP_VAL_C',
    'cargo_condition_status': 'CGO_COND_CD',
    'risk_classification': 'RISK_CLS_TXT',
    'delay_probability': 'DELAY_PROB_DEC',
    'port_congestion_level': 'PRT_CNG_LVL',
    'route_risk_level': 'RT_RSK_IDX'
}

# Keep only the columns we mapped for this demo and rename them
df_legacy = df[list(legacy_mapping.keys())].rename(columns=legacy_mapping)

# Add a fake ingestion flag to make it look like an automated legacy system
df_legacy['SYS_INGEST_FLAG'] = 'Y'

# 3. Connect to the selected MSSQL Server
print(f"Connecting to {args.target} MSSQL Database...")
# Use the pyodbc driver. (Ensure you have ODBC Driver 17 or 18 for SQL Server installed on your OS)
connection_string = (
        f"DRIVER={{ODBC Driver 18 for SQL Server}};"
        f"SERVER={connection_settings['host']},{connection_settings['port']};"
        f"DATABASE={connection_settings['database']};"
        f"UID={connection_settings['user']};"
        f"PWD={connection_settings['password']};"
        f"Encrypt={'yes' if connection_settings['encrypt'] else 'no'};"
        f"TrustServerCertificate={'yes' if connection_settings['trust_server_certificate'] else 'no'};"
    )

params = urllib.parse.quote_plus(connection_string)

engine = create_engine(f"mssql+pyodbc:///?odbc_connect={params}")

# 4. Ingest data into the messy table name
table_name = 'TBL_SC_FLEET_HIST_RAW'
print(f"Ingesting into {table_name}. This may take a minute...")
df_legacy.to_sql(table_name, engine, if_exists='replace', index=False, schema='dbo')

print("✅ Legacy data ingestion complete!")