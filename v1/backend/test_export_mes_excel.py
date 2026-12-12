"""MES 实际数据导出的采集边界测试，不连接真实 MES。"""
import unittest
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from export_mes_excel import SHEETS, collect_data, columns_for, write_workbook
from inspect_mes_api import ACTIONS, ApiError, FIELDS


class FakeClient:
    base_url = "http://example.invalid/newapi/aps"

    def __init__(self, failure=None):
        self.failure = failure
        self.calls = []

    def fetch(self, action, page, size):
        self.calls.append((action, page))
        if action == self.failure:
            raise ApiError("MES 服务端异常", 500)
        records = [{key: "示例" for key in FIELDS[action]}]
        return {"result": records, "total": 1}


class ExportTests(unittest.TestCase):
    def test_writer_accepts_export_diagnostic_before_final_json(self):
        completed = subprocess.CompletedProcess([], 0, 'Inspect result written to file: temporary\n{"sheets": []}\n', '')
        with tempfile.TemporaryDirectory(prefix="mes-export-test-") as folder:
            with patch("export_mes_excel.subprocess.run", return_value=completed):
                result = write_workbook({}, Path(folder) / "new.xlsx", Path("node.exe"), Path("node_modules"))
        self.assertEqual(result, {"sheets": []})

    def test_failed_sheet_is_blank_and_other_interfaces_continue(self):
        client = FakeClient("wip")
        data = collect_data(client)
        self.assertEqual(len(client.calls), 5)
        self.assertEqual(data["interfaces"]["wip"]["rows"], [])
        self.assertEqual(data["interfaces"]["wip"]["status"], "读取失败")
        self.assertEqual(data["interfaces"]["wip"]["columns"], list(zip(FIELDS["wip"], SHEETS["wip"][1])))
        self.assertEqual(data["interfaces"]["lot_flow"]["status"], "成功")

    def test_failure_on_later_page_discards_incomplete_sheet(self):
        class LaterFailure(FakeClient):
            def fetch(self, action, page, size):
                if action == "plan_machine":
                    if page == 2:
                        raise ApiError("网络中断")
                    return {"total": 2, "result": [{"process_plan": "路线", "step_name": "站", "machine_name": "机"}]}
                return super().fetch(action, page, size)

        result = collect_data(LaterFailure(), page_size=1)
        self.assertEqual(result["interfaces"]["plan_machine"]["rows"], [])
        self.assertEqual(result["interfaces"]["plan_machine"]["status"], "读取失败")

    def test_pagination_warning_makes_sheet_blank(self):
        class Capped(FakeClient):
            def fetch(self, *args):
                return {"total": 100, "result": [{"machine_name": "A"}]}

        result = collect_data(Capped(), page_size=500)
        for item in result["interfaces"].values():
            self.assertEqual(item["rows"], [])
            self.assertEqual(item["status"], "读取失败")

    def test_zero_rows_are_success_and_have_headers(self):
        class Empty(FakeClient):
            def fetch(self, *args):
                return {"total": 0, "result": []}

        result = collect_data(Empty())
        for item in result["interfaces"].values():
            self.assertEqual(item["status"], "成功（无数据）")
            self.assertEqual(item["reported_total"], 0)
            self.assertTrue(item["columns"])

    def test_extra_fields_preserved_and_missing_fields_not_invented(self):
        columns = columns_for("machine", [{"machine_name": "001", "custom": "value"}])
        self.assertIn(("custom", "custom"), columns)
        self.assertEqual(columns[:3], list(zip(FIELDS["machine"], SHEETS["machine"][1])))

    def test_raw_values_and_nulls_are_not_rewritten(self):
        record = {"machine_name": "001", "uph": 0, "machine_status": None}

        class Raw(FakeClient):
            def fetch(self, action, page, size):
                return {"total": 1, "result": [dict(record)]}

        data = collect_data(Raw())
        self.assertEqual(data["interfaces"]["machine"]["rows"][0], record)
        self.assertTrue(data["interfaces"]["wip"]["note"])


if __name__ == "__main__":
    unittest.main()
