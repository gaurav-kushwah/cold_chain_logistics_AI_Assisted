# cold_chain_logistics_AI_Assisted

## Ingest the legacy dataset into SQL Server

The script loads `data/raw/dynamic_supply_chain_logistics_dataset.csv`, maps its
columns to the legacy schema, and writes the result to
`dbo.TBL_SC_FLEET_HIST_RAW`. It replaces the table on each run.

Run against the local Docker SQL Server:

```powershell
python scripts/ingest_legacy_data.py
```

To ingest into AWS SQL Server (for example, an Amazon RDS for SQL Server
instance), add these settings to the project `.env` file:

```dotenv
AWS_SQL_SERVER_HOST=your-instance.abcdef123456.region.rds.amazonaws.com
AWS_SQL_SERVER_PORT=1433
AWS_SQL_DATABASE=your_database
AWS_SQL_ADMIN_USER=your_user
AWS_SQL_ADMIN_PASSWORD=your_password
AWS_SQL_ENCRYPT=true
AWS_SQL_TRUST_SERVER_CERTIFICATE=false
```

Then run:

```powershell
python scripts/ingest_legacy_data.py --target aws
```

Use the database name and credentials provisioned for your instance. The AWS
database user needs permission to create, drop, and write tables because each
ingestion replaces the destination table. Ensure the instance is reachable from
your network and that its security group permits inbound SQL Server traffic
(typically TCP 1433) from your client. Keep `.env` private; do not commit
credentials.