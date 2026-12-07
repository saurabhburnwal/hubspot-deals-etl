"""BE-2 HubSpot dlt Lakehouse pipeline: 8 resources -> MinIO Parquet -> ClickHouse views.

Supports:
- 8 HubSpot resources: contacts, companies, deals, tickets, line_items, engagements, pipelines, owners
- Incremental updated_at cursor tracking in dlt state + persistent SQLite offset/cursor checkpoints
- dlt filesystem destination writing compressed Parquet under /hubspot/{resource}/year=YYYY/month=MM/
- Parallel multi-threaded execution across independent resources
- Cooperative Pause/Resume and kill -9 crash recovery with zero duplicates
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timezone
import io
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

import boto3
from botocore.client import Config as BotoConfig
from botocore.exceptions import ClientError
import dlt
import pyarrow.parquet as pq

from config import get_config
from services.clickhouse_service import HubSpotClickHouseService
from services.data_source import parse_bool, parse_int, parse_hubspot_datetime
from services.hubspot_api_service import HubSpotAPIService

logger = logging.getLogger(__name__)

ALL_RESOURCES = (
    "contacts",
    "companies",
    "deals",
    "tickets",
    "line_items",
    "engagements",
    "pipelines",
    "owners",
)

RESOURCE_HINTS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "contacts": {
        "id": {"data_type": "text", "nullable": False},
        "firstname": {"data_type": "text"},
        "lastname": {"data_type": "text"},
        "email": {"data_type": "text"},
        "jobtitle": {"data_type": "text"},
        "lifecyclestage": {"data_type": "text"},
        "associatedcompanyid": {"data_type": "text"},
        "hubspot_owner_id": {"data_type": "text"},
        "created_at": {"data_type": "timestamp"},
        "updated_at": {"data_type": "timestamp"},
        "_tenant_id": {"data_type": "text", "nullable": False},
        "_job_id": {"data_type": "text", "nullable": False},
        "_extracted_at": {"data_type": "timestamp", "nullable": False},
    },
    "companies": {
        "id": {"data_type": "text", "nullable": False},
        "name": {"data_type": "text"},
        "domain": {"data_type": "text"},
        "industry": {"data_type": "text"},
        "annualrevenue": {"data_type": "double"},
        "country": {"data_type": "text"},
        "hubspot_owner_id": {"data_type": "text"},
        "created_at": {"data_type": "timestamp"},
        "updated_at": {"data_type": "timestamp"},
        "_tenant_id": {"data_type": "text", "nullable": False},
        "_job_id": {"data_type": "text", "nullable": False},
        "_extracted_at": {"data_type": "timestamp", "nullable": False},
    },
    "deals": {
        "id": {"data_type": "text", "nullable": False},
        "dealname": {"data_type": "text"},
        "amount": {"data_type": "double"},
        "dealstage": {"data_type": "text"},
        "pipeline": {"data_type": "text"},
        "dealtype": {"data_type": "text"},
        "description": {"data_type": "text"},
        "hs_priority": {"data_type": "text"},
        "hs_is_closed": {"data_type": "bool"},
        "hs_is_closed_won": {"data_type": "bool"},
        "hs_deal_stage_probability": {"data_type": "double"},
        "hubspot_owner_id": {"data_type": "text"},
        "company_id": {"data_type": "text"},
        "closedate": {"data_type": "timestamp"},
        "created_at": {"data_type": "timestamp"},
        "updated_at": {"data_type": "timestamp"},
        "_tenant_id": {"data_type": "text", "nullable": False},
        "_job_id": {"data_type": "text", "nullable": False},
        "_extracted_at": {"data_type": "timestamp", "nullable": False},
    },
    "tickets": {
        "id": {"data_type": "text", "nullable": False},
        "subject": {"data_type": "text"},
        "content": {"data_type": "text"},
        "hs_pipeline": {"data_type": "text"},
        "hs_pipeline_stage": {"data_type": "text"},
        "hs_ticket_priority": {"data_type": "text"},
        "hubspot_owner_id": {"data_type": "text"},
        "created_at": {"data_type": "timestamp"},
        "updated_at": {"data_type": "timestamp"},
        "_tenant_id": {"data_type": "text", "nullable": False},
        "_job_id": {"data_type": "text", "nullable": False},
        "_extracted_at": {"data_type": "timestamp", "nullable": False},
    },
    "line_items": {
        "id": {"data_type": "text", "nullable": False},
        "name": {"data_type": "text"},
        "price": {"data_type": "double"},
        "quantity": {"data_type": "bigint"},
        "amount": {"data_type": "double"},
        "hs_product_id": {"data_type": "text"},
        "created_at": {"data_type": "timestamp"},
        "updated_at": {"data_type": "timestamp"},
        "_tenant_id": {"data_type": "text", "nullable": False},
        "_job_id": {"data_type": "text", "nullable": False},
        "_extracted_at": {"data_type": "timestamp", "nullable": False},
    },
    "engagements": {
        "id": {"data_type": "text", "nullable": False},
        "hs_engagement_type": {"data_type": "text"},
        "hs_body_preview": {"data_type": "text"},
        "hs_timestamp": {"data_type": "timestamp"},
        "hubspot_owner_id": {"data_type": "text"},
        "created_at": {"data_type": "timestamp"},
        "updated_at": {"data_type": "timestamp"},
        "_tenant_id": {"data_type": "text", "nullable": False},
        "_job_id": {"data_type": "text", "nullable": False},
        "_extracted_at": {"data_type": "timestamp", "nullable": False},
    },
    "pipelines": {
        "id": {"data_type": "text", "nullable": False},
        "object_type": {"data_type": "text"},
        "pipeline_id": {"data_type": "text"},
        "pipeline_label": {"data_type": "text"},
        "stage_id": {"data_type": "text"},
        "stage_label": {"data_type": "text"},
        "display_order": {"data_type": "bigint"},
        "probability": {"data_type": "double"},
        "is_closed": {"data_type": "bool"},
        "updated_at": {"data_type": "timestamp"},
        "_tenant_id": {"data_type": "text", "nullable": False},
        "_job_id": {"data_type": "text", "nullable": False},
        "_extracted_at": {"data_type": "timestamp", "nullable": False},
    },
    "owners": {
        "id": {"data_type": "text", "nullable": False},
        "email": {"data_type": "text"},
        "first_name": {"data_type": "text"},
        "last_name": {"data_type": "text"},
        "user_id": {"data_type": "bigint"},
        "created_at": {"data_type": "timestamp"},
        "updated_at": {"data_type": "timestamp"},
        "_tenant_id": {"data_type": "text", "nullable": False},
        "_job_id": {"data_type": "text", "nullable": False},
        "_extracted_at": {"data_type": "timestamp", "nullable": False},
    },
}


def _to_float(val: Any) -> Optional[float]:
    if val in (None, ""):
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class BE2StateStore:
    """Persistent SQLite store tracking parallel BE-2 jobs, offsets, updated_at cursors, and logs."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _conn(self):
        with self._lock:
            conn = sqlite3.connect(self.db_path, timeout=30.0)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS be2_jobs (
                    job_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    resources_json TEXT NOT NULL,
                    total_records INTEGER DEFAULT 0,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    error_message TEXT
                );

                CREATE TABLE IF NOT EXISTS be2_checkpoints (
                    job_id TEXT NOT NULL,
                    resource_name TEXT NOT NULL,
                    after_cursor TEXT,
                    record_offset INTEGER DEFAULT 0,
                    cursor_updated_at TEXT,
                    batch_num INTEGER DEFAULT 0,
                    status TEXT NOT NULL,
                    last_load_id TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (job_id, resource_name)
                );

                CREATE TABLE IF NOT EXISTS be2_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    resource_name TEXT,
                    message TEXT NOT NULL
                );
                """
            )

    def create_job(self, job_id: str, tenant_id: str, resources: List[str]) -> Dict[str, Any]:
        now = _utc_now()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO be2_jobs (job_id, tenant_id, status, resources_json, started_at) VALUES (?, ?, 'running', ?, ?)",
                (job_id, tenant_id, json.dumps(resources), now),
            )
            for res in resources:
                conn.execute(
                    "INSERT INTO be2_checkpoints (job_id, resource_name, status, updated_at) VALUES (?, ?, 'pending', ?)",
                    (job_id, res, now),
                )
        return self.get_job(job_id)

    def update_job_status(self, job_id: str, status: str, error_message: Optional[str] = None) -> None:
        finished = _utc_now() if status in ("completed", "failed") else None
        with self._conn() as conn:
            conn.execute(
                "UPDATE be2_jobs SET status = ?, finished_at = COALESCE(?, finished_at), error_message = ? WHERE job_id = ?",
                (status, finished, error_message, job_id),
            )

    def save_checkpoint(
        self,
        job_id: str,
        resource_name: str,
        after_cursor: Optional[str],
        clear_cursor: bool,
        record_offset: int,
        cursor_updated_at: Optional[str],
        batch_num: int,
        status: str,
        last_load_id: Optional[str] = None,
    ) -> None:
        now = _utc_now()
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE be2_checkpoints
                SET after_cursor = ?, record_offset = ?, cursor_updated_at = COALESCE(?, cursor_updated_at),
                    batch_num = ?, status = ?, last_load_id = COALESCE(?, last_load_id), updated_at = ?
                WHERE job_id = ? AND resource_name = ?
                """,
                (
                    None if clear_cursor else after_cursor,
                    record_offset,
                    cursor_updated_at,
                    batch_num,
                    status,
                    last_load_id,
                    now,
                    job_id,
                    resource_name,
                ),
            )
            tot = conn.execute(
                "SELECT COALESCE(SUM(record_offset), 0) AS s FROM be2_checkpoints WHERE job_id = ?",
                (job_id,),
            ).fetchone()["s"]
            conn.execute("UPDATE be2_jobs SET total_records = ? WHERE job_id = ?", (int(tot), job_id))

    def get_checkpoint(self, job_id: str, resource_name: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM be2_checkpoints WHERE job_id = ? AND resource_name = ?",
                (job_id, resource_name),
            ).fetchone()
            return dict(row) if row else None

    def add_log(self, job_id: str, message: str, resource_name: Optional[str] = None) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO be2_logs (job_id, timestamp, resource_name, message) VALUES (?, ?, ?, ?)",
                (job_id, _utc_now(), resource_name, message),
            )

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM be2_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                return None
            cps = conn.execute(
                "SELECT * FROM be2_checkpoints WHERE job_id = ? ORDER BY resource_name", (job_id,)
            ).fetchall()
            d = dict(row)
            d["resources"] = json.loads(d.pop("resources_json"))
            d["checkpoints"] = [dict(c) for c in cps]
            return d

    def list_jobs(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM be2_jobs ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["resources"] = json.loads(d.pop("resources_json"))
                cps = conn.execute(
                    "SELECT * FROM be2_checkpoints WHERE job_id = ? ORDER BY resource_name", (d["job_id"],)
                ).fetchall()
                d["checkpoints"] = [dict(c) for c in cps]
                out.append(d)
            return out

    def get_logs(self, job_id: str, limit: int = 200) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM be2_logs WHERE job_id = ? ORDER BY id DESC LIMIT ?", (job_id, limit)
            ).fetchall()
            return [dict(r) for r in reversed(rows)]


class HubSpotLakehouseService:
    """Runs parallel dlt Parquet extraction to MinIO and loads ClickHouse tables/views."""

    def __init__(self):
        self.cfg = get_config()
        self.store = BE2StateStore(self.cfg.BE2_STATE_DB_PATH)
        self.clickhouse = HubSpotClickHouseService(
            host=self.cfg.CLICKHOUSE_HOST,
            port=self.cfg.CLICKHOUSE_PORT,
            username=self.cfg.CLICKHOUSE_USER,
            password=self.cfg.CLICKHOUSE_PASSWORD,
            database=self.cfg.CLICKHOUSE_DATABASE,
            minio_endpoint=self.cfg.MINIO_ENDPOINT,
            minio_access_key=self.cfg.MINIO_ACCESS_KEY,
            minio_secret_key=self.cfg.MINIO_SECRET_KEY,
            minio_bucket=self.cfg.MINIO_BUCKET,
        )
        self._executor = ThreadPoolExecutor(max_workers=2)
        self._pause_flags: Dict[str, threading.Event] = {}
        self._active_futures: Dict[str, Any] = {}
        self._lock = threading.Lock()

    def _s3(self):
        return boto3.client(
            "s3",
            endpoint_url=self.cfg.MINIO_ENDPOINT,
            aws_access_key_id=self.cfg.MINIO_ACCESS_KEY,
            aws_secret_access_key=self.cfg.MINIO_SECRET_KEY,
            config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"}),
            region_name="us-east-1",
        )

    def ensure_bucket(self) -> None:
        s3 = self._s3()
        try:
            s3.head_bucket(Bucket=self.cfg.MINIO_BUCKET)
        except ClientError:
            try:
                s3.create_bucket(Bucket=self.cfg.MINIO_BUCKET)
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code", "") not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                    raise

    def list_minio_files(self, prefix: str = "hubspot/", max_keys: int = 5000) -> List[Dict[str, Any]]:
        self.ensure_bucket()
        s3 = self._s3()
        items: List[Dict[str, Any]] = []
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.cfg.MINIO_BUCKET, Prefix=prefix, PaginationConfig={"MaxItems": max_keys}):
            for obj in page.get("Contents", []):
                items.append({
                    "key": obj["Key"],
                    "size_bytes": obj["Size"],
                    "last_modified": obj["LastModified"].isoformat(),
                })
        items.sort(key=lambda x: x["last_modified"], reverse=True)
        return items

    def preview_minio_file(self, key: str, max_rows: int = 20) -> Dict[str, Any]:
        s3 = self._s3()
        raw = s3.get_object(Bucket=self.cfg.MINIO_BUCKET, Key=key)["Body"].read()
        pf = pq.ParquetFile(io.BytesIO(raw))
        table = pf.read()
        codec = pf.metadata.row_group(0).column(0).compression if pf.metadata.num_row_groups > 0 else "UNKNOWN"
        rows = [
            {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in r.items()}
            for r in table.slice(0, max_rows).to_pylist()
        ]
        return {
            "key": key,
            "format": "parquet",
            "compression": codec,
            "total_rows": table.num_rows,
            "columns": table.column_names,
            "rows": rows,
        }

    def _dlt_destination(self):
        return dlt.destinations.filesystem(
            bucket_url=f"s3://{self.cfg.MINIO_BUCKET}",
            credentials={
                "aws_access_key_id": self.cfg.MINIO_ACCESS_KEY,
                "aws_secret_access_key": self.cfg.MINIO_SECRET_KEY,
                "endpoint_url": self.cfg.MINIO_ENDPOINT,
                "region_name": "us-east-1",
                "s3_url_style": "path",
            },
            layout="{table_name}/year={YYYY}/month={MM}/{load_id}.{file_id}.{ext}",
        )

    def start_job(
        self,
        access_token: str,
        tenant_id: str = "be2_tenant",
        resources: Optional[List[str]] = None,
        job_id: Optional[str] = None,
        background: bool = True,
    ) -> Dict[str, Any]:
        selected = resources or list(ALL_RESOURCES)
        invalid = [r for r in selected if r not in ALL_RESOURCES]
        if invalid:
            raise ValueError(f"Unsupported HubSpot resources: {invalid}")

        jid = job_id or f"hs-be2-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
        pause_ev = threading.Event()
        with self._lock:
            self._pause_flags[jid] = pause_ev

        job = self.store.create_job(jid, tenant_id, selected)
        self.store.add_log(jid, f"Started BE-2 parallel ingestion for tenant={tenant_id} resources={selected}")

        if background:
            fut = self._executor.submit(self.run_job_blocking, jid, tenant_id, access_token, selected, pause_ev)
            with self._lock:
                self._active_futures[jid] = fut
            return job
        return self.run_job_blocking(jid, tenant_id, access_token, selected, pause_ev)

    def pause_job(self, job_id: str) -> Dict[str, Any]:
        job = self.store.get_job(job_id)
        if not job:
            raise KeyError(f"Job {job_id} not found")
        if job["status"] != "running":
            raise ValueError(f"Cannot pause job in status={job['status']}")
        with self._lock:
            ev = self._pause_flags.setdefault(job_id, threading.Event())
            ev.set()
            fut = self._active_futures.get(job_id)
        self.store.update_job_status(job_id, "paused")
        self.store.add_log(job_id, "[CHECKPOINT] Pause requested; halting resources at page boundaries")
        if fut:
            try:
                fut.result(timeout=20)
            except Exception:
                pass
        return self.store.get_job(job_id)

    def resume_job(self, job_id: str, access_token: str, background: bool = True) -> Dict[str, Any]:
        job = self.store.get_job(job_id)
        if not job:
            raise KeyError(f"Job {job_id} not found")
        if job["status"] not in ("paused", "failed", "running"):
            raise ValueError(f"Cannot resume job in status={job['status']}")
        with self._lock:
            prev_fut = self._active_futures.get(job_id)
        if prev_fut:
            try:
                prev_fut.result(timeout=20)
            except Exception:
                pass

        pause_ev = threading.Event()
        with self._lock:
            self._pause_flags[job_id] = pause_ev
        self.store.update_job_status(job_id, "running")
        pending = [cp["resource_name"] for cp in job["checkpoints"] if cp["status"] != "completed"]
        self.store.add_log(job_id, f"[CHECKPOINT] Resuming from checkpoints for resources={pending}")
        if background:
            fut = self._executor.submit(self.run_job_blocking, job_id, job["tenant_id"], access_token, pending, pause_ev)
            with self._lock:
                self._active_futures[job_id] = fut
            return self.store.get_job(job_id)
        return self.run_job_blocking(job_id, job["tenant_id"], access_token, pending, pause_ev)

    def run_job_blocking(
        self,
        job_id: str,
        tenant_id: str,
        access_token: str,
        resources: Optional[List[str]] = None,
        pause_ev: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        self.ensure_bucket()
        self.clickhouse.ensure_schema_and_views()
        ev = pause_ev or threading.Event()
        selected = resources or [
            cp["resource_name"]
            for cp in (self.store.get_job(job_id) or {}).get("checkpoints", [])
            if cp["status"] != "completed"
        ]
        errors: List[str] = []

        with ThreadPoolExecutor(max_workers=self.cfg.BE2_MAX_WORKERS) as pool:
            futs = {
                pool.submit(self._ingest_resource, job_id, tenant_id, access_token, res, ev): res
                for res in selected
            }
            for fut in as_completed(futs):
                res = futs[fut]
                try:
                    fut.result()
                except Exception as exc:
                    errors.append(f"{res}: {exc}")
                    self.store.add_log(job_id, f"ERROR in {res}: {exc}", resource_name=res)

        job = self.store.get_job(job_id)
        if errors:
            self.store.update_job_status(job_id, "failed", "; ".join(errors))
        elif ev.is_set() or (job and job["status"] == "paused"):
            self.store.update_job_status(job_id, "paused")
        else:
            self.store.update_job_status(job_id, "completed")
            self.store.add_log(job_id, f"Completed BE-2 job total_records={job['total_records']}")
        return self.store.get_job(job_id)

    def _is_paused(self, job_id: str, pause_ev: threading.Event) -> bool:
        if pause_ev.is_set():
            return True
        job = self.store.get_job(job_id)
        return bool(job and job.get("status") == "paused")

    def _transform_record(self, resource_name: str, rec: Dict[str, Any], tenant_id: str, job_id: str, extracted_at: datetime) -> Dict[str, Any]:
        props = rec.get("properties") or {}
        if resource_name == "contacts":
            return {
                "id": str(rec["id"]),
                "firstname": props.get("firstname"),
                "lastname": props.get("lastname"),
                "email": props.get("email"),
                "jobtitle": props.get("jobtitle"),
                "lifecyclestage": props.get("lifecyclestage"),
                "associatedcompanyid": props.get("associatedcompanyid"),
                "hubspot_owner_id": props.get("hubspot_owner_id"),
                "created_at": parse_hubspot_datetime(rec.get("createdAt")),
                "updated_at": parse_hubspot_datetime(rec.get("updatedAt")),
                "_tenant_id": tenant_id,
                "_job_id": job_id,
                "_extracted_at": extracted_at,
            }
        if resource_name == "companies":
            return {
                "id": str(rec["id"]),
                "name": props.get("name"),
                "domain": props.get("domain"),
                "industry": props.get("industry"),
                "annualrevenue": _to_float(props.get("annualrevenue")),
                "country": props.get("country"),
                "hubspot_owner_id": props.get("hubspot_owner_id"),
                "created_at": parse_hubspot_datetime(rec.get("createdAt")),
                "updated_at": parse_hubspot_datetime(rec.get("updatedAt")),
                "_tenant_id": tenant_id,
                "_job_id": job_id,
                "_extracted_at": extracted_at,
            }
        if resource_name == "deals":
            assoc = (((rec.get("associations") or {}).get("companies") or {}).get("results") or [])
            company_id = str(assoc[0]["id"]) if assoc else None
            return {
                "id": str(rec["id"]),
                "dealname": props.get("dealname"),
                "amount": _to_float(props.get("amount")),
                "dealstage": props.get("dealstage"),
                "pipeline": props.get("pipeline") or "default",
                "dealtype": props.get("dealtype"),
                "description": props.get("description"),
                "hs_priority": props.get("hs_priority"),
                "hs_is_closed": parse_bool(props.get("hs_is_closed")),
                "hs_is_closed_won": parse_bool(props.get("hs_is_closed_won")),
                "hs_deal_stage_probability": _to_float(props.get("hs_deal_stage_probability")),
                "hubspot_owner_id": props.get("hubspot_owner_id"),
                "company_id": company_id,
                "closedate": parse_hubspot_datetime(props.get("closedate")),
                "created_at": parse_hubspot_datetime(rec.get("createdAt")),
                "updated_at": parse_hubspot_datetime(rec.get("updatedAt")),
                "_tenant_id": tenant_id,
                "_job_id": job_id,
                "_extracted_at": extracted_at,
            }
        if resource_name == "tickets":
            return {
                "id": str(rec["id"]),
                "subject": props.get("subject"),
                "content": props.get("content"),
                "hs_pipeline": props.get("hs_pipeline"),
                "hs_pipeline_stage": props.get("hs_pipeline_stage"),
                "hs_ticket_priority": props.get("hs_ticket_priority"),
                "hubspot_owner_id": props.get("hubspot_owner_id"),
                "created_at": parse_hubspot_datetime(rec.get("createdAt")),
                "updated_at": parse_hubspot_datetime(rec.get("updatedAt")),
                "_tenant_id": tenant_id,
                "_job_id": job_id,
                "_extracted_at": extracted_at,
            }
        if resource_name == "line_items":
            return {
                "id": str(rec["id"]),
                "name": props.get("name"),
                "price": _to_float(props.get("price")),
                "quantity": parse_int(props.get("quantity")),
                "amount": _to_float(props.get("amount")),
                "hs_product_id": props.get("hs_product_id"),
                "created_at": parse_hubspot_datetime(rec.get("createdAt")),
                "updated_at": parse_hubspot_datetime(rec.get("updatedAt")),
                "_tenant_id": tenant_id,
                "_job_id": job_id,
                "_extracted_at": extracted_at,
            }
        if resource_name == "engagements":
            return {
                "id": str(rec["id"]),
                "hs_engagement_type": props.get("hs_engagement_type"),
                "hs_body_preview": props.get("hs_body_preview"),
                "hs_timestamp": parse_hubspot_datetime(props.get("hs_timestamp")),
                "hubspot_owner_id": props.get("hubspot_owner_id"),
                "created_at": parse_hubspot_datetime(rec.get("createdAt")),
                "updated_at": parse_hubspot_datetime(rec.get("updatedAt")),
                "_tenant_id": tenant_id,
                "_job_id": job_id,
                "_extracted_at": extracted_at,
            }
        # owners
        return {
            "id": str(rec["id"]),
            "email": rec.get("email"),
            "first_name": rec.get("firstName"),
            "last_name": rec.get("lastName"),
            "user_id": parse_int(rec.get("userId")),
            "created_at": parse_hubspot_datetime(rec.get("createdAt")),
            "updated_at": parse_hubspot_datetime(rec.get("updatedAt")),
            "_tenant_id": tenant_id,
            "_job_id": job_id,
            "_extracted_at": extracted_at,
        }

    def _ingest_resource(
        self,
        job_id: str,
        tenant_id: str,
        access_token: str,
        resource_name: str,
        pause_ev: threading.Event,
    ) -> None:
        cp = self.store.get_checkpoint(job_id, resource_name)
        if cp and cp["status"] == "completed":
            return

        after = cp.get("after_cursor") if cp else None
        offset = int(cp.get("record_offset") or 0) if cp else 0
        batch_num = int(cp.get("batch_num") or 0) if cp else 0
        cursor_ts = cp.get("cursor_updated_at") if cp else None

        base_url = (
            self.cfg.HUBSPOT_MOCK_URL
            if str(access_token).startswith("pat-mock-")
            else self.cfg.HUBSPOT_API_BASE_URL
        )
        api = HubSpotAPIService(
            base_url=base_url,
            timeout=self.cfg.HUBSPOT_API_TIMEOUT,
            rate_limit_requests=self.cfg.HUBSPOT_RATE_LIMIT_REQUESTS,
            rate_limit_window_seconds=self.cfg.HUBSPOT_RATE_LIMIT_WINDOW_SECONDS,
            max_retries=self.cfg.HUBSPOT_MAX_RETRIES,
            retry_backoff_seconds=self.cfg.HUBSPOT_RETRY_BACKOFF_SECONDS,
        )

        # Isolated dlt pipeline dir per resource prevents multi-thread working-dir locks
        # while maintaining dlt incremental state across runs!
        pipelines_dir = os.path.join(self.cfg.DLT_WORKING_DIR, "be2_pipelines")
        os.makedirs(pipelines_dir, exist_ok=True)
        pipeline = dlt.pipeline(
            pipeline_name=f"hubspot_be2_{resource_name}",
            pipelines_dir=pipelines_dir,
            destination=self._dlt_destination(),
            dataset_name="hubspot",
        )

        # Pipelines & Owners are small reference resources
        if resource_name == "pipelines":
            extracted_at = datetime.now(timezone.utc)
            rows = []
            for obj_type in ("deals", "tickets"):
                for p in api.get_pipelines(obj_type, access_token):
                    for st in p.get("stages") or []:
                        meta = st.get("metadata") or {}
                        rows.append({
                            "id": f"{obj_type}:{p['id']}:{st['id']}",
                            "object_type": obj_type,
                            "pipeline_id": str(p["id"]),
                            "pipeline_label": p.get("label"),
                            "stage_id": str(st["id"]),
                            "stage_label": st.get("label"),
                            "display_order": parse_int(st.get("displayOrder")),
                            "probability": _to_float(meta.get("probability")),
                            "is_closed": parse_bool(meta.get("isClosed")),
                            "updated_at": extracted_at,
                            "_tenant_id": tenant_id,
                            "_job_id": job_id,
                            "_extracted_at": extracted_at,
                        })
            self._load_batch_dlt_and_ch(pipeline, resource_name, rows, job_id, 1, None, len(rows), extracted_at.isoformat(), "completed")
            return

        if resource_name == "owners":
            extracted_at = datetime.now(timezone.utc)
            page = api.get_owners(access_token, limit=100)
            rows = [self._transform_record("owners", r, tenant_id, job_id, extracted_at) for r in page.get("results", [])]
            self._load_batch_dlt_and_ch(pipeline, resource_name, rows, job_id, 1, None, len(rows), extracted_at.isoformat(), "completed")
            return

        # Paginated CRM objects with pause/resume + kill -9 checkpointing
        while True:
            if self._is_paused(job_id, pause_ev):
                self.store.save_checkpoint(
                    job_id, resource_name, after, False, offset, cursor_ts, batch_num, "paused"
                )
                self.store.add_log(
                    job_id,
                    f"[CHECKPOINT] Resource {resource_name} paused at offset={offset} cursor={after} updated_at={cursor_ts}",
                    resource_name=resource_name,
                )
                return

            assocs = ["companies"] if resource_name == "deals" else None
            page = api.get_objects_page(
                resource_name,
                access_token,
                limit=self.cfg.BE2_PAGE_SIZE,
                after=after,
                associations=assocs,
            )
            extracted_at = datetime.now(timezone.utc)
            raw_results = page.get("results") or []
            rows = [self._transform_record(resource_name, rec, tenant_id, job_id, extracted_at) for rec in raw_results]

            next_after = api.next_cursor(page)
            batch_num += 1
            offset += len(rows)
            if rows:
                max_u = max((r["updated_at"] for r in rows if r.get("updated_at")), default=extracted_at)
                cursor_ts = max_u.isoformat()

            status = "completed" if not next_after else "running"
            self._load_batch_dlt_and_ch(
                pipeline, resource_name, rows, job_id, batch_num, next_after, offset, cursor_ts, status
            )

            if not next_after:
                return
            after = next_after
            if self.cfg.BE2_BATCH_DELAY_SECONDS > 0:
                time.sleep(self.cfg.BE2_BATCH_DELAY_SECONDS)

    def _load_batch_dlt_and_ch(
        self,
        pipeline,
        resource_name: str,
        rows: List[Dict[str, Any]],
        job_id: str,
        batch_num: int,
        next_after: Optional[str],
        offset: int,
        cursor_ts: Optional[str],
        status: str,
    ) -> None:
        load_id = None
        if rows:
            @dlt.resource(
                name=resource_name,
                write_disposition="append",
                primary_key="id",
                columns=RESOURCE_HINTS[resource_name],
            )
            def batch_resource():
                state = dlt.current.resource_state()
                state["job_id"] = job_id
                state["batch_num"] = batch_num
                state["record_offset"] = offset
                if cursor_ts:
                    prev = state.get("last_updated_at")
                    if not prev or cursor_ts > prev:
                        state["last_updated_at"] = cursor_ts
                yield rows

            load_info = pipeline.run(batch_resource(), loader_file_format="parquet")
            load_info.raise_on_failed_jobs()
            if load_info.loads_ids:
                load_id = load_info.loads_ids[0]
                self.clickhouse.ingest_dlt_load(resource_name, load_id)

        self.store.save_checkpoint(
            job_id=job_id,
            resource_name=resource_name,
            after_cursor=next_after,
            clear_cursor=(next_after is None),
            record_offset=offset,
            cursor_updated_at=cursor_ts,
            batch_num=batch_num,
            status=status,
            last_load_id=load_id,
        )
        self.store.add_log(
            job_id,
            f"[CHECKPOINT] Resource {resource_name} saved offset={offset} cursor={next_after} updated_at={cursor_ts} load_id={load_id}",
            resource_name=resource_name,
        )
