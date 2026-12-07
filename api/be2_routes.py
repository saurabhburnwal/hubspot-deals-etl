"""Flask routes and Web Console for HubSpot BE-2 (dlt -> MinIO Parquet -> ClickHouse views)."""

from pathlib import Path
from flask import Blueprint, jsonify, request, send_from_directory

from services.hubspot_lakehouse import ALL_RESOURCES, HubSpotLakehouseService

be2_bp = Blueprint("be2", __name__)
_service = None


def get_lakehouse() -> HubSpotLakehouseService:
    global _service
    if _service is None:
        _service = HubSpotLakehouseService()
    return _service


STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@be2_bp.route("/ui/")
@be2_bp.route("/ui")
def be2_console():
    return send_from_directory(str(STATIC_DIR), "console.html")


@be2_bp.route("/api/be2/health", methods=["GET"])
def be2_health():
    svc = get_lakehouse()
    ch = svc.clickhouse.health_check()
    try:
        svc.ensure_bucket()
        minio_ok = True
        minio_err = None
    except Exception as exc:
        minio_ok = False
        minio_err = str(exc)
    ok = ch.get("healthy") and minio_ok
    return jsonify({
        "status": "healthy" if ok else "degraded",
        "resources": list(ALL_RESOURCES),
        "clickhouse": ch,
        "minio": {"healthy": minio_ok, "bucket": svc.cfg.MINIO_BUCKET, "error": minio_err},
    }), (200 if ok else 503)


@be2_bp.route("/api/be2/jobs/start", methods=["POST"])
def be2_start():
    body = request.get_json(silent=True) or {}
    token = body.get("accessToken") or "pat-mock-valid"
    tenant_id = body.get("organizationId") or "be2_tenant"
    resources = body.get("resources")
    try:
        job = get_lakehouse().start_job(access_token=token, tenant_id=tenant_id, resources=resources, background=True)
        return jsonify({"success": True, "job": job}), 202
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@be2_bp.route("/api/be2/jobs", methods=["GET"])
def be2_list_jobs():
    return jsonify({"jobs": get_lakehouse().store.list_jobs()})


@be2_bp.route("/api/be2/jobs/<job_id>", methods=["GET"])
def be2_get_job(job_id: str):
    svc = get_lakehouse()
    job = svc.store.get_job(job_id)
    if not job:
        return jsonify({"success": False, "error": "Job not found"}), 404
    return jsonify({"job": job, "logs": svc.store.get_logs(job_id)})


@be2_bp.route("/api/be2/jobs/<job_id>/pause", methods=["POST"])
def be2_pause(job_id: str):
    try:
        job = get_lakehouse().pause_job(job_id)
        return jsonify({"success": True, "job": job})
    except KeyError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@be2_bp.route("/api/be2/jobs/<job_id>/resume", methods=["POST"])
def be2_resume(job_id: str):
    body = request.get_json(silent=True) or {}
    token = body.get("accessToken") or "pat-mock-valid"
    try:
        job = get_lakehouse().resume_job(job_id, access_token=token, background=True)
        return jsonify({"success": True, "job": job}), 202
    except KeyError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@be2_bp.route("/api/be2/minio/files", methods=["GET"])
def be2_minio_files():
    prefix = request.args.get("prefix", "hubspot/")
    try:
        files = get_lakehouse().list_minio_files(prefix=prefix)
        return jsonify({"bucket": get_lakehouse().cfg.MINIO_BUCKET, "prefix": prefix, "files": files})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@be2_bp.route("/api/be2/minio/preview", methods=["GET"])
def be2_minio_preview():
    key = request.args.get("key", "")
    if not key:
        return jsonify({"success": False, "error": "Missing key parameter"}), 400
    try:
        return jsonify(get_lakehouse().preview_minio_file(key))
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@be2_bp.route("/api/be2/clickhouse/counts", methods=["GET"])
def be2_ch_counts():
    try:
        return jsonify({"counts": get_lakehouse().clickhouse.get_counts()})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@be2_bp.route("/api/be2/clickhouse/query", methods=["POST"])
def be2_ch_query():
    body = request.get_json(silent=True) or {}
    sql = body.get("sql") or "SELECT * FROM v_hubspot_deal_pipeline LIMIT 20"
    try:
        return jsonify(get_lakehouse().clickhouse.run_select(sql))
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500
