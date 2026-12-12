"""用模拟接口验证分页和统计；不访问 MES，也不读写正式 storage。"""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from inspect_mes_api import ApiError, Client, build_report, inspect_action, main


class FakeClient:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def fetch(self, action, page, page_size):
        self.calls.append((action, page, page_size))
        return self.pages[page - 1]


def page(rows, total):
    return {"result": rows, "total": total}


class InspectorTests(unittest.TestCase):
    def test_overview_requests_only_one_row(self):
        client = FakeClient([page([{"machine_name": "PRIVATE_DEVICE", "uph": 0}], 12000)])
        report, _ = inspect_action(client, "machine")
        self.assertEqual(client.calls, [("machine", 1, 1)])
        self.assertEqual(report["reported_total_first"], 12000)
        self.assertEqual(report["fields"]["uph"]["numeric"]["zero_rows"], 1)
        self.assertNotIn("PRIVATE_DEVICE", json.dumps(report))
        self.assertFalse(report["pagination_complete"])

    def test_full_scan_and_duplicate_keys(self):
        client = FakeClient([page([{"machine_name": "A"}, {"machine_name": "B"}], 3),
                             page([{"machine_name": "A"}], 3)])
        report, _ = inspect_action(client, "machine", True, 2)
        self.assertTrue(report["pagination_complete"])
        self.assertEqual(report["duplicate_key_rows"], 1)

    def test_early_page_end_is_incomplete(self):
        report, _ = inspect_action(FakeClient([page([{"machine_name": "A"}], 5000)]),
                                   "machine", True, 500)
        self.assertFalse(report["pagination_complete"])
        self.assertTrue(report["warnings"])

    def test_repeated_page_is_incomplete(self):
        rows = [{"machine_name": "A"}, {"machine_name": "B"}]
        report, _ = inspect_action(FakeClient([page(rows, 6), page(rows, 6)]),
                                   "machine", True, 2)
        self.assertEqual(report["rows_examined"], 2)
        self.assertFalse(report["pagination_complete"])

    def test_changed_total_is_incomplete(self):
        client = FakeClient([page([{"machine_name": "A"}], 2),
                             page([{"machine_name": "B"}], 3),
                             page([{"machine_name": "C"}], 3)])
        report, _ = inspect_action(client, "machine", True, 1)
        self.assertFalse(report["pagination_complete"])

    def test_cross_checks_expose_existing_overlap_problem(self):
        lot = {"order_code": "PRIVATE_ORDER", "lot_num": "PRIVATE_LOT"}
        records = {"machine": [{"machine_name": "M"}], "plan_machine": [],
                   "priority": [{"order_code": "PRIVATE_ORDER", "priority": 1}],
                   "wip": [dict(lot, machine_name="", start_time="")],
                   "lot_flow": [dict(lot, next_step="WB1")]}

        class AllClient:
            def fetch(self, action, number, size):
                return page(records[action], len(records[action]))

        report = build_report(AllClient(), full_scan=True)
        checks = report["cross_checks"]
        self.assertEqual(checks["next_step_lots_existing_engine_would_exclude"], 1)
        self.assertEqual(checks["wip_rows_without_machine"], 1)
        self.assertNotIn("PRIVATE_ORDER", json.dumps(report))
        self.assertNotIn("PRIVATE_LOT", json.dumps(report))

    def test_auth_failure_stops_remaining_requests(self):
        class Denied:
            def fetch(self, *args):
                raise ApiError("鉴权失败", 401)

        report = build_report(Denied())
        self.assertEqual(len(report["interfaces"]), 1)
        self.assertNotIn("cross_checks", report)

    def test_client_does_not_expose_error_body_or_token(self):
        client = Client("http://example.invalid/newapi/aps", "SECRET_TOKEN", 30)
        error = HTTPError(client.base_url, 401, "SECRET_TOKEN", {}, None)
        with patch.object(client.opener, "open", side_effect=error):
            with self.assertRaises(ApiError) as caught:
                client.fetch("machine", 1, 1)
        self.assertNotIn("SECRET_TOKEN", str(caught.exception))

    def test_cli_reports_original_mes_error_in_stdout_and_json(self):
        client = Client("http://example.invalid/newapi/aps", "SECRET_TOKEN", 30)
        message = "SQLSTATE[HY000]: General error: 1525 Incorrect DATETIME value: ''"

        def respond(request, timeout):
            action = request.full_url.split("?", 1)[0].rsplit("/", 1)[-1]
            if action == "machine":
                body = io.BytesIO(json.dumps({"message": "设备查询失败 SECRET_TOKEN"}).encode())
                raise HTTPError(request.full_url, 500, "Internal Server Error", {}, body)
            payload = {"status": 200, "total": 0, "result": [], "page": 1, "page_size": 1}
            if action == "wip":
                payload.update(status=500, message=message)
            return io.BytesIO(json.dumps(payload).encode())

        with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as stdout:
            output = Path(tmp) / "report.json"
            with patch("inspect_mes_api.Client", return_value=client), \
                 patch("inspect_mes_api.getpass.getpass", return_value=client.token), \
                 patch.object(client.opener, "open", side_effect=respond):
                status = main(["--base-url", client.base_url, "--prompt-token", "--output", str(output)])
            self.assertEqual(status, 1)
            report = json.loads(stdout.getvalue())
            self.assertEqual(report, json.loads(output.read_text(encoding="utf-8")))
        self.assertEqual(report["interfaces"]["wip"], {"status": "error", "message": message, "code": 500})
        self.assertEqual(report["interfaces"]["machine"]["message"], "设备查询失败 [REDACTED]")

    def test_client_checks_business_status_and_pagination(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(self.payload).encode()

        client = Client("http://example.invalid/newapi/aps", "SECRET_TOKEN", 30)
        payload = {"status": 401, "message": "SECRET_TOKEN"}
        with patch.object(client.opener, "open", return_value=Response(payload)):
            with self.assertRaises(ApiError) as caught:
                client.fetch("machine", 1, 1)
            self.assertNotIn("SECRET_TOKEN", str(caught.exception))
        payload = {"status": 200, "total": 10, "result": [], "page": 1, "page_size": 500}
        with patch.object(client.opener, "open", return_value=Response(payload)):
            with self.assertRaises(ApiError):
                client.fetch("machine", 2, 500)


if __name__ == "__main__":
    unittest.main()
