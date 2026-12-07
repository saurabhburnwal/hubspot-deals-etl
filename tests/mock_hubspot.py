#!/usr/bin/env python3
"""
Mock of the HubSpot CRM v3 endpoints used by both the Deals-only Postgres API
and the 8-resource BE-2 dlt Parquet/ClickHouse pipeline.

Endpoints:
    GET /crm/v3/objects/contacts|companies|deals|tickets|line_items|engagements
    GET /crm/v3/properties/<object>
    GET /crm/v3/pipelines/deals|tickets
    GET /crm/v3/owners
    GET /account-info/v3/details
    POST /crm/v3/objects/deals/batch/create
"""

import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

VALID = "pat-mock-valid"
NOSCOPE = "pat-mock-noscope"

BASE_DEALS = [
    ("Acme Corp - Starter Plan", "5000", "qualifiedtobuy", "newbusiness", "2026-12-08T17:00:00Z"),
    ("Globex - Analytics Add-on", "25000", "presentationscheduled", "existingbusiness", "2026-12-23T17:00:00Z"),
    ("Initech - Enterprise Migration", "50000", "closedwon", "newbusiness", "2026-10-29T17:00:00Z"),
    ("Umbrella Health - Data Platform", "75000", "closedlost", "newbusiness", "2026-10-19T17:00:00Z"),
    ("Stark Industries - Global Rollout", "100000", "contractsent", "newbusiness", "2027-01-07T17:00:00Z"),
]

PROPERTY_META = [
    {"name": "dealname", "type": "string"}, {"name": "amount", "type": "number"},
    {"name": "dealstage", "type": "enumeration"}, {"name": "pipeline", "type": "enumeration"},
    {"name": "closedate", "type": "datetime"}, {"name": "createdate", "type": "datetime"},
    {"name": "hs_lastmodifieddate", "type": "datetime"}, {"name": "dealtype", "type": "enumeration"},
    {"name": "description", "type": "string"}, {"name": "hs_is_closed", "type": "bool"},
    {"name": "hs_is_closed_won", "type": "bool"}, {"name": "hs_deal_stage_probability", "type": "number"},
    {"name": "hs_object_id", "type": "number"}, {"name": "hs_priority", "type": "enumeration"},
    {"name": "days_to_close", "type": "number"}, {"name": "hs_acv", "type": "number"},
    {"name": "hubspot_owner_id", "type": "enumeration"},
]

PIPELINES_DATA = {
    "deals": [
        {
            "id": "default",
            "label": "Sales Pipeline",
            "displayOrder": 0,
            "stages": [
                {"id": "appointmentscheduled", "label": "Appointment Scheduled", "displayOrder": 0, "metadata": {"probability": "0.2", "isClosed": "false"}},
                {"id": "qualifiedtobuy", "label": "Qualified To Buy", "displayOrder": 1, "metadata": {"probability": "0.4", "isClosed": "false"}},
                {"id": "presentationscheduled", "label": "Presentation Scheduled", "displayOrder": 2, "metadata": {"probability": "0.6", "isClosed": "false"}},
                {"id": "contractsent", "label": "Contract Sent", "displayOrder": 3, "metadata": {"probability": "0.9", "isClosed": "false"}},
                {"id": "closedwon", "label": "Closed Won", "displayOrder": 4, "metadata": {"probability": "1.0", "isClosed": "true"}},
                {"id": "closedlost", "label": "Closed Lost", "displayOrder": 5, "metadata": {"probability": "0.0", "isClosed": "true"}},
            ],
        }
    ],
    "tickets": [
        {
            "id": "0",
            "label": "Support Pipeline",
            "displayOrder": 0,
            "stages": [
                {"id": "1", "label": "New", "displayOrder": 0, "metadata": {"isClosed": "false"}},
                {"id": "2", "label": "Waiting on contact", "displayOrder": 1, "metadata": {"isClosed": "false"}},
                {"id": "4", "label": "Closed", "displayOrder": 2, "metadata": {"isClosed": "true"}},
            ],
        }
    ],
}


def _iso(base: datetime, hours: int) -> str:
    return (base + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def build_deals(count: int):
    base = datetime(2026, 11, 8, 10, 0, tzinfo=timezone.utc)
    deals = []
    for i in range(count):
        name, amount, stage, dtype, close = BASE_DEALS[i % len(BASE_DEALS)]
        deal_id = str(40000000000 + i + 1)
        company_id = str(30000000000 + (i % max(1, count)) + 1)
        owner_id = str(101 + (i % 4))
        closed = stage in ("closedwon", "closedlost")
        created_iso = "2026-11-08T10:00:00.000Z" if count == 5 else _iso(base, i * 2)
        updated_iso = "2026-11-08T10:05:00.000Z" if count == 5 else _iso(base, i * 2 + 1)
        deals.append({
            "id": deal_id,
            "properties": {
                "dealname": name if i < len(BASE_DEALS) else f"{name} #{i + 1}",
                "amount": amount,
                "dealstage": stage,
                "pipeline": "default",
                "closedate": close,
                "createdate": created_iso,
                "hs_lastmodifieddate": updated_iso,
                "dealtype": dtype,
                "description": f"Mock deal {i + 1}",
                "hs_is_closed": str(closed).lower(),
                "hs_is_closed_won": str(stage == "closedwon").lower(),
                "hs_deal_stage_probability": "1" if stage == "closedwon" else ("0" if closed else "0.4"),
                "hs_object_id": deal_id,
                "hs_priority": "high",
                "days_to_close": "30",
                "hs_acv": None,
                "hubspot_owner_id": owner_id,
            },
            "associations": {"companies": {"results": [{"id": company_id, "type": "deal_to_company"}]}},
            "createdAt": created_iso,
            "updatedAt": updated_iso,
            "archived": False,
        })
    return deals


def build_objects(object_type: str, count: int):
    if object_type == "deals":
        return build_deals(count)
    base = datetime(2026, 11, 8, 8, 0, tzinfo=timezone.utc)
    items = []
    for i in range(count):
        c_iso = _iso(base, i * 2)
        u_iso = _iso(base, i * 2 + 1)
        if object_type == "companies":
            oid = str(30000000000 + i + 1)
            cname = BASE_DEALS[i % len(BASE_DEALS)][0].split(" - ")[0]
            props = {
                "name": cname if i < len(BASE_DEALS) else f"{cname} #{i + 1}",
                "domain": f"{cname.lower().replace(' ', '')}{i + 1}.example.com",
                "industry": ["WEALTH_MANAGEMENT", "FINANCIAL_SERVICES", "BANKING", "TECHNOLOGY"][i % 4],
                "annualrevenue": str(1000000 * ((i % 10) + 1)),
                "country": ["USA", "UK", "Canada", "Singapore"][i % 4],
                "hubspot_owner_id": str(101 + (i % 4)),
                "hs_lastmodifieddate": u_iso,
            }
        elif object_type == "contacts":
            oid = str(20000000000 + i + 1)
            props = {
                "firstname": f"Client{i + 1}",
                "lastname": f"Advisor{i + 1}",
                "email": f"client{i + 1}@wealth{i + 1}.example.com",
                "jobtitle": ["CIO", "Managing Director", "Portfolio Manager", "VP Finance"][i % 4],
                "lifecyclestage": ["opportunity", "customer", "lead"][i % 3],
                "associatedcompanyid": str(30000000000 + i + 1),
                "hubspot_owner_id": str(101 + (i % 4)),
                "hs_lastmodifieddate": u_iso,
            }
        elif object_type == "tickets":
            oid = str(50000000000 + i + 1)
            props = {
                "subject": f"Client onboarding request #{i + 1}",
                "content": f"KYC verification and account funding ticket #{i + 1}",
                "hs_pipeline": "0",
                "hs_pipeline_stage": ["1", "2", "4"][i % 3],
                "hs_ticket_priority": ["LOW", "MEDIUM", "HIGH"][i % 3],
                "hubspot_owner_id": str(101 + (i % 4)),
                "hs_lastmodifieddate": u_iso,
            }
        elif object_type == "line_items":
            oid = str(60000000000 + i + 1)
            props = {
                "name": ["Advisory Fee", "Compliance Suite", "Data Lake Add-on"][i % 3],
                "price": str(2500 * ((i % 5) + 1)),
                "quantity": str((i % 4) + 1),
                "amount": str(2500 * ((i % 5) + 1) * ((i % 4) + 1)),
                "hs_product_id": str(7000 + (i % 5)),
                "hs_lastmodifieddate": u_iso,
            }
        else:  # engagements
            oid = str(70000000000 + i + 1)
            props = {
                "hs_engagement_type": ["CALL", "EMAIL", "MEETING", "NOTE"][i % 4],
                "hs_timestamp": u_iso,
                "hs_body_preview": f"Portfolio review touchpoint #{i + 1}",
                "hubspot_owner_id": str(101 + (i % 4)),
                "hs_lastmodifieddate": u_iso,
            }
        items.append({
            "id": oid,
            "properties": props,
            "createdAt": c_iso,
            "updatedAt": u_iso,
            "archived": False,
        })
    return items


def build_owners():
    return [
        {"id": "101", "email": "alice@glynac.ai", "firstName": "Alice", "lastName": "Mercer", "userId": 1001, "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-11-01T00:00:00Z", "archived": False},
        {"id": "102", "email": "bob@glynac.ai", "firstName": "Bob", "lastName": "Chen", "userId": 1002, "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-11-01T00:00:00Z", "archived": False},
        {"id": "103", "email": "cara@glynac.ai", "firstName": "Cara", "lastName": "Patel", "userId": 1003, "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-11-01T00:00:00Z", "archived": False},
        {"id": "104", "email": "diego@glynac.ai", "firstName": "Diego", "lastName": "Silva", "userId": 1004, "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-11-01T00:00:00Z", "archived": False},
    ]


class MockHubSpot:
    OBJECT_TYPES = ("contacts", "companies", "deals", "tickets", "line_items", "engagements")

    def __init__(self, host="127.0.0.1", port=0, deal_count=5, rate_limit_every=0):
        self.deals = build_deals(deal_count)
        self.objects = {obj: (self.deals if obj == "deals" else build_objects(obj, deal_count)) for obj in self.OBJECT_TYPES}
        self.owners = build_owners()
        self.rate_limit_every = rate_limit_every
        self.deal_requests = 0
        self.requests = []
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body, headers=None):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-HubSpot-RateLimit-Max", "150")
                self.send_header("X-HubSpot-RateLimit-Remaining", "149")
                self.send_header("X-HubSpot-RateLimit-Interval-Milliseconds", "10000")
                self.send_header("X-HubSpot-RateLimit-Daily", "250000")
                self.send_header("X-HubSpot-RateLimit-Daily-Remaining", "249000")
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urlparse(self.path)
                if url.path == "/health":
                    return self._send(200, {"status": "healthy", "service": "hubspot_mock"})
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                mock.requests.append((url.path, q))
                token = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
                if token not in (VALID, NOSCOPE):
                    return self._send(401, {"status": "error", "category": "INVALID_AUTHENTICATION",
                                            "message": "Authentication credentials not found.",
                                            "correlationId": "mock-401"})

                if url.path.startswith("/crm/v3/objects/"):
                    obj_type = url.path.removeprefix("/crm/v3/objects/").strip("/")
                    if obj_type not in mock.objects:
                        return self._send(404, {"status": "error", "message": "Not found"})
                    if token == NOSCOPE and obj_type == "deals":
                        return self._send(403, {"status": "error", "category": "MISSING_SCOPES",
                                                "message": "This app hasn't been granted all required scopes",
                                                "correlationId": "mock-403"})
                    if obj_type == "deals":
                        mock.deal_requests += 1
                        if mock.rate_limit_every and mock.deal_requests % mock.rate_limit_every == 0:
                            return self._send(429, {"status": "error", "category": "RATE_LIMITS",
                                                    "policyName": "TEN_SECONDLY_ROLLING",
                                                    "message": "You have reached your ten_secondly_rolling limit."},
                                              {"Retry-After": "1"})
                    dataset = mock.objects[obj_type]
                    limit = min(int(q.get("limit", 10)), 100)
                    start = int(q.get("after", 0))
                    wanted = q.get("properties", "").split(",") if q.get("properties") else None
                    page = []
                    for d in dataset[start:start + limit]:
                        props = d["properties"]
                        if wanted:
                            props = {k: props.get(k) for k in wanted}
                        rec = {**d, "properties": props}
                        if not q.get("associations"):
                            rec.pop("associations", None)
                        page.append(rec)
                    body = {"results": page}
                    nxt = start + limit
                    if nxt < len(dataset):
                        body["paging"] = {"next": {"after": str(nxt), "link": f"?after={nxt}"}}
                    return self._send(200, body)

                if url.path.startswith("/crm/v3/properties/"):
                    obj_type = url.path.removeprefix("/crm/v3/properties/").strip("/")
                    if obj_type == "deals":
                        return self._send(200, {"results": PROPERTY_META})
                    return self._send(200, {"results": []})

                if url.path.startswith("/crm/v3/pipelines/"):
                    obj_type = url.path.removeprefix("/crm/v3/pipelines/").strip("/")
                    return self._send(200, {"results": PIPELINES_DATA.get(obj_type, [])})

                if url.path == "/crm/v3/owners":
                    return self._send(200, {"results": mock.owners})

                if url.path == "/account-info/v3/details":
                    return self._send(200, {"portalId": 12345678, "accountType": "DEVELOPER_TEST",
                                            "timeZone": "US/Eastern", "companyCurrency": "USD"})

                return self._send(404, {"status": "error", "message": "Not found", "category": "OBJECT_NOT_FOUND"})

            def do_POST(self):
                url = urlparse(self.path)
                token = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
                if token != VALID:
                    return self._send(401, {"status": "error", "category": "INVALID_AUTHENTICATION",
                                            "message": "Authentication credentials not found."})
                if url.path != "/crm/v3/objects/deals/batch/create":
                    return self._send(404, {"status": "error", "message": "Not found"})
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                created = []
                for item in body.get("inputs", []):
                    deal_id = str(40000000000 + len(mock.deals) + 1)
                    deal = {"id": deal_id, "properties": {**item["properties"], "hs_object_id": deal_id},
                            "createdAt": "2026-11-08T10:00:00.000Z", "updatedAt": "2026-11-08T10:00:00.000Z",
                            "archived": False}
                    mock.deals.append(deal)
                    created.append(deal)
                return self._send(201, {"status": "COMPLETE", "results": created})

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://{host}:{self.port}"

    def start(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    count = int(os.environ.get("MOCK_DEAL_COUNT", 60))
    m = MockHubSpot("0.0.0.0", port, count, int(os.environ.get("MOCK_429_EVERY", 0)))
    print(f"Mock HubSpot listening on {m.base_url} (count={count})", flush=True)
    m.server.serve_forever()
