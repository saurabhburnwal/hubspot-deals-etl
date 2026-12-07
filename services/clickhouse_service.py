"""ClickHouse loader & analytical views for HubSpot BE-2 Parquet lakehouse."""

import re
import threading
from typing import Any, Dict, List

import clickhouse_connect


TABLE_DDL: Dict[str, str] = {
    "contacts": """
        CREATE TABLE IF NOT EXISTS {db}.hubspot_contacts (
            id String,
            firstname Nullable(String),
            lastname Nullable(String),
            email Nullable(String),
            jobtitle Nullable(String),
            lifecyclestage Nullable(String),
            associatedcompanyid Nullable(String),
            hubspot_owner_id Nullable(String),
            created_at Nullable(DateTime64(3, 'UTC')),
            updated_at Nullable(DateTime64(3, 'UTC')),
            _tenant_id String,
            _job_id String,
            _extracted_at DateTime64(3, 'UTC')
        ) ENGINE = ReplacingMergeTree(_extracted_at)
        PARTITION BY _tenant_id
        ORDER BY (_tenant_id, id)
    """,
    "companies": """
        CREATE TABLE IF NOT EXISTS {db}.hubspot_companies (
            id String,
            name Nullable(String),
            domain Nullable(String),
            industry Nullable(String),
            annualrevenue Nullable(Float64),
            country Nullable(String),
            hubspot_owner_id Nullable(String),
            created_at Nullable(DateTime64(3, 'UTC')),
            updated_at Nullable(DateTime64(3, 'UTC')),
            _tenant_id String,
            _job_id String,
            _extracted_at DateTime64(3, 'UTC')
        ) ENGINE = ReplacingMergeTree(_extracted_at)
        PARTITION BY _tenant_id
        ORDER BY (_tenant_id, id)
    """,
    "deals": """
        CREATE TABLE IF NOT EXISTS {db}.hubspot_deals (
            id String,
            dealname Nullable(String),
            amount Nullable(Float64),
            dealstage Nullable(String),
            pipeline Nullable(String),
            dealtype Nullable(String),
            description Nullable(String),
            hs_priority Nullable(String),
            hs_is_closed Nullable(Bool),
            hs_is_closed_won Nullable(Bool),
            hs_deal_stage_probability Nullable(Float64),
            hubspot_owner_id Nullable(String),
            company_id Nullable(String),
            closedate Nullable(DateTime64(3, 'UTC')),
            created_at Nullable(DateTime64(3, 'UTC')),
            updated_at Nullable(DateTime64(3, 'UTC')),
            _tenant_id String,
            _job_id String,
            _extracted_at DateTime64(3, 'UTC')
        ) ENGINE = ReplacingMergeTree(_extracted_at)
        PARTITION BY _tenant_id
        ORDER BY (_tenant_id, id)
    """,
    "tickets": """
        CREATE TABLE IF NOT EXISTS {db}.hubspot_tickets (
            id String,
            subject Nullable(String),
            content Nullable(String),
            hs_pipeline Nullable(String),
            hs_pipeline_stage Nullable(String),
            hs_ticket_priority Nullable(String),
            hubspot_owner_id Nullable(String),
            created_at Nullable(DateTime64(3, 'UTC')),
            updated_at Nullable(DateTime64(3, 'UTC')),
            _tenant_id String,
            _job_id String,
            _extracted_at DateTime64(3, 'UTC')
        ) ENGINE = ReplacingMergeTree(_extracted_at)
        PARTITION BY _tenant_id
        ORDER BY (_tenant_id, id)
    """,
    "line_items": """
        CREATE TABLE IF NOT EXISTS {db}.hubspot_line_items (
            id String,
            name Nullable(String),
            price Nullable(Float64),
            quantity Nullable(Int64),
            amount Nullable(Float64),
            hs_product_id Nullable(String),
            created_at Nullable(DateTime64(3, 'UTC')),
            updated_at Nullable(DateTime64(3, 'UTC')),
            _tenant_id String,
            _job_id String,
            _extracted_at DateTime64(3, 'UTC')
        ) ENGINE = ReplacingMergeTree(_extracted_at)
        PARTITION BY _tenant_id
        ORDER BY (_tenant_id, id)
    """,
    "engagements": """
        CREATE TABLE IF NOT EXISTS {db}.hubspot_engagements (
            id String,
            hs_engagement_type Nullable(String),
            hs_body_preview Nullable(String),
            hs_timestamp Nullable(DateTime64(3, 'UTC')),
            hubspot_owner_id Nullable(String),
            created_at Nullable(DateTime64(3, 'UTC')),
            updated_at Nullable(DateTime64(3, 'UTC')),
            _tenant_id String,
            _job_id String,
            _extracted_at DateTime64(3, 'UTC')
        ) ENGINE = ReplacingMergeTree(_extracted_at)
        PARTITION BY _tenant_id
        ORDER BY (_tenant_id, id)
    """,
    "pipelines": """
        CREATE TABLE IF NOT EXISTS {db}.hubspot_pipelines (
            id String,
            object_type Nullable(String),
            pipeline_id Nullable(String),
            pipeline_label Nullable(String),
            stage_id Nullable(String),
            stage_label Nullable(String),
            display_order Nullable(Int64),
            probability Nullable(Float64),
            is_closed Nullable(Bool),
            updated_at Nullable(DateTime64(3, 'UTC')),
            _tenant_id String,
            _job_id String,
            _extracted_at DateTime64(3, 'UTC')
        ) ENGINE = ReplacingMergeTree(_extracted_at)
        PARTITION BY _tenant_id
        ORDER BY (_tenant_id, id)
    """,
    "owners": """
        CREATE TABLE IF NOT EXISTS {db}.hubspot_owners (
            id String,
            email Nullable(String),
            first_name Nullable(String),
            last_name Nullable(String),
            user_id Nullable(Int64),
            created_at Nullable(DateTime64(3, 'UTC')),
            updated_at Nullable(DateTime64(3, 'UTC')),
            _tenant_id String,
            _job_id String,
            _extracted_at DateTime64(3, 'UTC')
        ) ENGINE = ReplacingMergeTree(_extracted_at)
        PARTITION BY _tenant_id
        ORDER BY (_tenant_id, id)
    """,
}

TABLE_COLS: Dict[str, List[str]] = {
    "contacts": ["id", "firstname", "lastname", "email", "jobtitle", "lifecyclestage", "associatedcompanyid", "hubspot_owner_id", "created_at", "updated_at", "_tenant_id", "_job_id", "_extracted_at"],
    "companies": ["id", "name", "domain", "industry", "annualrevenue", "country", "hubspot_owner_id", "created_at", "updated_at", "_tenant_id", "_job_id", "_extracted_at"],
    "deals": ["id", "dealname", "amount", "dealstage", "pipeline", "dealtype", "description", "hs_priority", "hs_is_closed", "hs_is_closed_won", "hs_deal_stage_probability", "hubspot_owner_id", "company_id", "closedate", "created_at", "updated_at", "_tenant_id", "_job_id", "_extracted_at"],
    "tickets": ["id", "subject", "content", "hs_pipeline", "hs_pipeline_stage", "hs_ticket_priority", "hubspot_owner_id", "created_at", "updated_at", "_tenant_id", "_job_id", "_extracted_at"],
    "line_items": ["id", "name", "price", "quantity", "amount", "hs_product_id", "created_at", "updated_at", "_tenant_id", "_job_id", "_extracted_at"],
    "engagements": ["id", "hs_engagement_type", "hs_body_preview", "hs_timestamp", "hubspot_owner_id", "created_at", "updated_at", "_tenant_id", "_job_id", "_extracted_at"],
    "pipelines": ["id", "object_type", "pipeline_id", "pipeline_label", "stage_id", "stage_label", "display_order", "probability", "is_closed", "updated_at", "_tenant_id", "_job_id", "_extracted_at"],
    "owners": ["id", "email", "first_name", "last_name", "user_id", "created_at", "updated_at", "_tenant_id", "_job_id", "_extracted_at"],
}


class HubSpotClickHouseService:
    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        database: str,
        minio_endpoint: str,
        minio_access_key: str,
        minio_secret_key: str,
        minio_bucket: str,
    ):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.database = database
        self.minio_endpoint = minio_endpoint.rstrip("/")
        self.minio_access_key = minio_access_key
        self.minio_secret_key = minio_secret_key
        self.minio_bucket = minio_bucket
        self._schema_lock = threading.Lock()
        self._schema_ready = False
        self._local = threading.local()

    def _client(self, database: str = "default"):
        cache = getattr(self._local, "clients", None)
        if cache is None:
            cache = {}
            self._local.clients = cache
        client = cache.get(database)
        if client is None:
            client = clickhouse_connect.get_client(
                host=self.host,
                port=self.port,
                username=self.username,
                password=self.password,
                database=database,
                connect_timeout=10,
                send_receive_timeout=60,
            )
            cache[database] = client
        return client

    def health_check(self) -> Dict[str, Any]:
        try:
            ver = self._client().command("SELECT version()")
            return {"healthy": True, "version": str(ver)}
        except Exception as exc:
            return {"healthy": False, "error": str(exc)}

    def ensure_schema_and_views(self, force: bool = False) -> None:
        if self._schema_ready and not force:
            return
        with self._schema_lock:
            if self._schema_ready and not force:
                return
            self._apply_schema_and_views()
            self._schema_ready = True

    def _apply_schema_and_views(self) -> None:
        self._client().command(f"CREATE DATABASE IF NOT EXISTS {self.database}")
        c = self._client(self.database)
        for ddl in TABLE_DDL.values():
            c.command(ddl.format(db=self.database))

        c.command(
            f"""
            CREATE OR REPLACE VIEW {self.database}.v_hubspot_deal_pipeline AS
            SELECT
                d.id AS deal_id,
                d.dealname AS dealname,
                d.amount AS amount,
                d.dealstage AS dealstage,
                coalesce(p.stage_label, d.dealstage) AS stage_label,
                d.pipeline AS pipeline_id,
                coalesce(p.pipeline_label, d.pipeline) AS pipeline_label,
                coalesce(p.probability, d.hs_deal_stage_probability) AS stage_probability,
                d.company_id AS company_id,
                c.name AS company_name,
                c.domain AS company_domain,
                c.industry AS company_industry,
                d.hubspot_owner_id AS owner_id,
                trim(concat(coalesce(o.first_name, ''), ' ', coalesce(o.last_name, ''))) AS owner_name,
                d.closedate AS closedate,
                d.hs_is_closed AS is_closed,
                d.hs_is_closed_won AS is_closed_won,
                d._tenant_id AS tenant_id,
                d.updated_at AS updated_at
            FROM (SELECT * FROM {self.database}.hubspot_deals FINAL) AS d
            LEFT JOIN (SELECT * FROM {self.database}.hubspot_companies FINAL) AS c
                ON d._tenant_id = c._tenant_id AND d.company_id = c.id
            LEFT JOIN (SELECT * FROM {self.database}.hubspot_pipelines FINAL) AS p
                ON d._tenant_id = p._tenant_id AND p.object_type = 'deals' AND d.pipeline = p.pipeline_id AND d.dealstage = p.stage_id
            LEFT JOIN (SELECT * FROM {self.database}.hubspot_owners FINAL) AS o
                ON d._tenant_id = o._tenant_id AND d.hubspot_owner_id = o.id
            """
        )

        c.command(
            f"""
            CREATE OR REPLACE VIEW {self.database}.v_hubspot_owner_summary AS
            SELECT
                coalesce(o.id, d.hubspot_owner_id, 'unassigned') AS owner_id,
                trim(concat(coalesce(o.first_name, 'Unassigned'), ' ', coalesce(o.last_name, ''))) AS owner_name,
                o.email AS owner_email,
                count() AS deal_count,
                sum(coalesce(d.amount, 0)) AS pipeline_value,
                sumIf(coalesce(d.amount, 0), d.hs_is_closed_won = true) AS won_value
            FROM (SELECT * FROM {self.database}.hubspot_deals FINAL) AS d
            LEFT JOIN (SELECT * FROM {self.database}.hubspot_owners FINAL) AS o
                ON d._tenant_id = o._tenant_id AND d.hubspot_owner_id = o.id
            GROUP BY owner_id, owner_name, owner_email
            """
        )

    def ingest_dlt_load(self, resource_name: str, load_id: str) -> int:
        """Load Parquet files written by a specific dlt load_id into ClickHouse."""
        self.ensure_schema_and_views()
        cols = ", ".join(f"`{col}`" for col in TABLE_COLS[resource_name])
        s3_glob = f"{self.minio_endpoint}/{self.minio_bucket}/hubspot/{resource_name}/*/*/{load_id}.*.parquet"
        c = self._client(self.database)
        c.command(
            f"INSERT INTO {self.database}.hubspot_{resource_name} ({cols}) "
            f"SELECT {cols} FROM s3('{s3_glob}', '{self.minio_access_key}', '{self.minio_secret_key}', 'Parquet') "
            f"SETTINGS input_format_parquet_allow_missing_columns = 1"
        )
        return int(c.command(f"SELECT count() FROM {self.database}.hubspot_{resource_name} FINAL"))

    def get_counts(self) -> Dict[str, int]:
        self.ensure_schema_and_views()
        c = self._client(self.database)
        counts: Dict[str, int] = {}
        for res in TABLE_DDL:
            tbl = f"hubspot_{res}"
            counts[tbl] = int(c.command(f"SELECT count() FROM {self.database}.{tbl} FINAL"))
        for view in ("v_hubspot_deal_pipeline", "v_hubspot_owner_summary"):
            counts[view] = int(c.command(f"SELECT count() FROM {self.database}.{view}"))
        return counts

    def run_select(self, sql: str) -> Dict[str, Any]:
        cleaned = sql.strip().rstrip(";")
        if not re.match(r"^(SELECT|SHOW|DESCRIBE)\b", cleaned, re.IGNORECASE):
            raise ValueError("Only read-only SELECT, SHOW, or DESCRIBE queries allowed")
        if ";" in cleaned:
            raise ValueError("Multiple SQL statements not allowed")
        res = self._client(self.database).query(cleaned)
        rows = [
            {col: (val.isoformat() if hasattr(val, "isoformat") else val) for col, val in zip(res.column_names, r)}
            for r in res.result_rows[:200]
        ]
        return {"columns": list(res.column_names), "row_count": len(rows), "rows": rows}
