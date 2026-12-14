"""Check the shape of documented API denials using an in-process ASGI client."""

import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from examples.quiz.request import build

try:
    import httpx

    from archguard.api import http
    from archguard.api.access import Principal
except ModuleNotFoundError as exc:
    if exc.name not in {"httpx", "fastapi", "psycopg"}:
        raise
    raise unittest.SkipTest("Requires the agent image") from exc


class Denials(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_evidence_report_and_project_match_unknown_record(self) -> None:
        actor = Principal("quiz", uuid4(), uuid4(), "TEAM", 1, frozenset({"review"}))
        # The real database's owner filtering is exercised separately by check_api.py.
        # Here a missing row is the input to the HTTP error mapping.
        connect = self.enterContext(patch.object(http, "connect"))
        db = connect.return_value.__enter__.return_value
        db.execute.return_value.fetchone.return_value = None
        self.enterContext(patch.object(http, "token_digest", return_value="test-identity"))
        self.enterContext(patch.object(http, "authenticate", return_value=actor))
        crop = self.enterContext(patch.object(http, "crop"))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=http.app), base_url="http://test"
        ) as client:
            responses = [
                await client.get("/v2/projects/quiz/reviews/" + str(uuid4())),
                await client.get("/v2/projects/quiz/evidence/" + str(uuid4())),
                await client.post(
                    "/v2/projects/quiz/reviews",
                    json=dict(build("P01"), project_id="other"),
                    headers={"Idempotency-Key": uuid4().hex},
                ),
            ]
        crop.assert_not_called()
        for response in responses:
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.headers["content-type"], "application/json")
            self.assertIn("no-store", response.headers["cache-control"])
            request_id = response.headers["x-request-id"]
            self.assertEqual(UUID(request_id).version, 4)
            self.assertEqual(response.json(), {"code": "NOT_FOUND", "request_id": request_id})
            for header in ("content-disposition", "etag", "last-modified", "location"):
                self.assertNotIn(header, response.headers)
        self.assertEqual(len({r.headers["x-request-id"] for r in responses}), len(responses))
