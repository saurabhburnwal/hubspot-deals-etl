"""Unit tests for HubSpot BE-2 8-resource mock, transformations, and BE2StateStore."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("LOKI_ENABLED", "false")

from services.hubspot_api_service import HubSpotAPIService  # noqa: E402
from services.hubspot_lakehouse import ALL_RESOURCES, BE2StateStore, HubSpotLakehouseService  # noqa: E402
from tests.mock_hubspot import VALID, MockHubSpot  # noqa: E402


class BE2LakehouseTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockHubSpot(deal_count=12).start()
        self.api = HubSpotAPIService(base_url=self.mock.base_url)

    def tearDown(self):
        self.mock.stop()

    def test_all_eight_resources_served_by_mock(self):
        self.assertEqual(len(ALL_RESOURCES), 8)
        for obj in ("contacts", "companies", "deals", "tickets", "line_items", "engagements"):
            page = self.api.get_objects_page(obj, VALID, limit=5)
            self.assertEqual(len(page["results"]), 5)
            self.assertEqual(self.api.next_cursor(page), "5")
        pipelines = self.api.get_pipelines("deals", VALID)
        self.assertEqual(len(pipelines), 1)
        self.assertGreaterEqual(len(pipelines[0]["stages"]), 6)
        owners = self.api.get_owners(VALID)
        self.assertEqual(len(owners["results"]), 4)

    def test_state_store_checkpoint_and_pause_resume_state(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            store = BE2StateStore(f.name)
            store.create_job("j-be2", "org1", ["deals", "contacts"])
            store.save_checkpoint(
                "j-be2", "deals", "25", False, 25, "2026-11-08T12:00:00Z", 1, "paused", "load_1"
            )
            job = store.get_job("j-be2")
            self.assertEqual(job["total_records"], 25)
            cp = store.get_checkpoint("j-be2", "deals")
            self.assertEqual(cp["after_cursor"], "25")
            self.assertEqual(cp["status"], "paused")

    def test_transform_deals_extracts_company_association(self):
        page = self.api.get_objects_page("deals", VALID, limit=2, associations=["companies"])
        svc = HubSpotLakehouseService.__new__(HubSpotLakehouseService)
        row = svc._transform_record("deals", page["results"][0], "t1", "j1", datetime.now(timezone.utc))
        self.assertIsNotNone(row["company_id"])
        self.assertEqual(row["hubspot_owner_id"], "101")
        self.assertEqual(row["_tenant_id"], "t1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
