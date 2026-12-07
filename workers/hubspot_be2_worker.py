"""Standalone worker subprocess for HubSpot BE-2 parallel ingestion & kill -9 crash recovery."""

import argparse
import os
import sys

from services.hubspot_lakehouse import HubSpotLakehouseService


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job-id", required=True)
    ap.add_argument("--tenant-id", default="be2_crash_test")
    ap.add_argument("--token", default="pat-mock-valid")
    ap.add_argument("--resources", nargs="*", default=None)
    args = ap.parse_args()

    with open(f"/tmp/{args.job_id}.pid", "w") as pf:
        pf.write(str(os.getpid()))

    svc = HubSpotLakehouseService()
    existing = svc.store.get_job(args.job_id)
    if not existing:
        res = svc.start_job(
            access_token=args.token,
            tenant_id=args.tenant_id,
            resources=args.resources,
            job_id=args.job_id,
            background=False,
        )
    else:
        res = svc.resume_job(args.job_id, access_token=args.token, background=False)

    print(f"BE-2 worker finished status={res['status']} total_records={res['total_records']}", flush=True)
    return 0 if res["status"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
