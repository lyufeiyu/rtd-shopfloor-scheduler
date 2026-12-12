"""只读诊断 MES APS 接口；默认仅请求各接口第 1 页的 1 条记录。

输出规模、字段、质量统计和接口错误消息，不输出 result 中的原始生产记录。
使用 Python 标准库，独立于 RTD 服务及 storage。
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import getpass
import hashlib
import json
import math
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ACTIONS = ("machine", "plan_machine", "priority", "wip", "lot_flow")
KEYS = {
    "machine": ("machine_name",),
    "plan_machine": ("process_plan", "step_name", "machine_name"),
    "priority": ("order_code",),
    "wip": ("order_code", "lot_num"),
    "lot_flow": ("order_code", "lot_num"),
}
FIELDS = {
    "machine": ("machine_name", "uph", "machine_status"),
    "plan_machine": ("process_plan", "step_name", "machine_name"),
    "priority": ("order_code", "priority"),
    "wip": ("order_code", "lot_num", "machine_name", "step_name",
            "process_plan", "start_time", "qty"),
    "lot_flow": ("order_code", "lot_num", "qty", "process_plan",
                 "finished_step", "next_step"),
}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class ApiError(Exception):
    def __init__(self, message, status=None, server_message=None):
        super().__init__(message)
        self.status = status
        self.server_message = server_message


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 防止带认证头的请求被重定向到别的地址。
        return None


class Client:
    def __init__(self, base_url, token, timeout):
        parsed = urlsplit(base_url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("base-url 必须是无账号、查询参数和片段的 HTTP(S) 接口根地址。")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.opener = build_opener(NoRedirect())

    def _server_message(self, payload):
        message = payload.get("message") if isinstance(payload, dict) else None
        if isinstance(message, str) and message.strip():
            return message.replace(self.token, "[REDACTED]") if self.token else message
        return None

    def fetch(self, action, page, page_size):
        query = urlencode({"page": page, "page_size": page_size})
        request = Request(self.base_url + "/" + action + "?" + query,
                          headers={"X-APS-Token": self.token,
                                   "Accept": "application/json"}, method="GET")
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except HTTPError as exc:
            error_payload = None
            if exc.fp is not None:
                with exc:
                    try:
                        error_payload = json.load(exc)
                    except (ValueError, OSError):
                        pass
            raise ApiError("HTTP 请求失败，状态码 %s。" % exc.code, exc.code,
                           self._server_message(error_payload)) from None
        except (URLError, TimeoutError, OSError):
            raise ApiError("网络连接失败或超时，请检查地址、网络及 MES 服务。") from None
        except (ValueError, UnicodeError):
            raise ApiError("响应不是有效的 UTF-8 JSON，请确认接口路径。") from None
        if not isinstance(payload, dict):
            raise ApiError("响应必须是 JSON 对象。")
        if payload.get("status") != 200:
            status = payload.get("status")
            label = {401: "鉴权失败，请检查 Token 配置。",
                     404: "接口不存在，请检查长短路径及部署版本。",
                     500: "MES 服务端异常，请联系 MES 管理员。"}.get(
                         status if isinstance(status, int) else None,
                         "MES 返回非成功业务状态。")
            raise ApiError(label, status if isinstance(status, int) else None,
                           self._server_message(payload))
        rows, total = payload.get("result"), payload.get("total")
        if (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
                or type(total) is not int or total < 0):
            raise ApiError("响应的 result 或 total 不符合接口文档。")
        if type(payload.get("page")) is not int or payload["page"] != page:
            raise ApiError("返回页码与请求页码不一致，停止以避免重复读取。")
        if payload.get("page_size") != page_size or len(rows) > page_size:
            raise ApiError("返回分页大小与请求不一致，无法确认分页完整性。")
        return payload


def blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def summarize(action, rows, totals, pages, full_scan, warnings):
    fields = sorted(set(FIELDS[action]).union(*(set(row) for row in rows)))
    profile = {}
    for name in fields:
        values = [row[name] for row in rows if name in row]
        numeric = [value for value in values
                   if type(value) in (int, float) and math.isfinite(value)]
        profile[name] = {
            "missing_key_rows": len(rows) - len(values),
            "empty_value_rows": sum(blank(value) for value in values),
            "types": dict(Counter(type(value).__name__ for value in values)),
        }
        if numeric:
            profile[name]["numeric"] = {
                "count": len(numeric), "min": min(numeric), "max": max(numeric),
                "zero_rows": sum(value == 0 for value in numeric),
                "negative_rows": sum(value < 0 for value in numeric),
            }
    keys = [tuple(str(row[k]) for k in KEYS[action]) for row in rows
            if all(k in row and not blank(row[k]) for k in KEYS[action])]
    distinct = {}
    for name in ("machine_name", "order_code", "process_plan", "step_name", "next_step"):
        if name in fields:
            distinct[name] = len({str(row[name]) for row in rows
                                  if name in row and not blank(row[name])})
    report = {
        "status": "ok", "reported_total_first": totals[0],
        "reported_total_last": totals[-1], "rows_examined": len(rows),
        "pages_fetched": pages,
        "scope": "all_pages" if full_scan else "first_page_sample",
        "pagination_complete": bool(full_scan and not warnings and len(rows) == totals[0]),
        "fields": profile, "distinct_counts": distinct,
        "duplicate_key_rows": len(keys) - len(set(keys)),
        "missing_key_rows": len(rows) - len(keys), "warnings": warnings,
    }
    if action == "machine":
        statuses = Counter(row.get("machine_status") if row.get("machine_status") in
                           ("可用", "停机", "锁定") else "其他或缺失" for row in rows)
        report["machine_status_counts"] = dict(statuses)
    return report


def inspect_action(client, action, full_scan=False, page_size=500, max_pages=1000):
    rows, totals, warnings, fingerprints = [], [], [], set()
    size = page_size if full_scan else 1
    page = 1
    while True:
        payload = client.fetch(action, page, size)
        current = payload["result"]
        totals.append(payload["total"])
        if len(set(totals)) > 1 and "分页期间 total 发生变化，本次读取不构成一致快照。" not in warnings:
            warnings.append("分页期间 total 发生变化，本次读取不构成一致快照。")
        digest = hashlib.sha256(json.dumps(current, sort_keys=True, ensure_ascii=False).encode()).digest()
        if current and digest in fingerprints:
            warnings.append("检测到内容完全重复的分页，已停止；无法确认数据完整性。")
            break
        fingerprints.add(digest)
        rows.extend(current)
        if not full_scan:
            if totals[0] and not current:
                warnings.append("total 大于 0，但第一页没有记录。")
            break
        if len(rows) >= max(totals) or not current:
            if len(rows) != totals[-1] or len(rows) != totals[0]:
                warnings.append("读取条数与 total 不一致，请重新采集。")
            break
        if len(current) < size:
            warnings.append("分页提前结束但未达到 total，可能存在服务端限制。")
            break
        if page >= max_pages:
            warnings.append("达到 max-pages 限制，尚未读取完整数据。")
            break
        page += 1
    return summarize(action, rows, totals, page, full_scan, warnings), rows


def cross_checks(data):
    def pairs(action):
        return {(str(row["order_code"]), str(row["lot_num"])) for row in data[action]
                if not blank(row.get("order_code")) and not blank(row.get("lot_num"))}
    wip, flow = pairs("wip"), pairs("lot_flow")
    next_pairs = {(str(row["order_code"]), str(row["lot_num"]))
                  for row in data["lot_flow"] if not blank(row.get("next_step"))
                  and not blank(row.get("order_code")) and not blank(row.get("lot_num"))}
    devices = {str(row["machine_name"]) for row in data["machine"]
               if not blank(row.get("machine_name"))}
    return {
        "wip_unique_lots": len(wip), "flow_unique_lots": len(flow),
        "lots_in_both_wip_and_flow": len(wip & flow),
        "flow_lots_with_next_step": len(next_pairs),
        "next_step_lots_existing_engine_would_exclude": len(next_pairs & wip),
        "flow_lots_missing_from_wip": len(flow - wip),
        "wip_lots_missing_from_flow": len(wip - flow),
        "wip_rows_without_machine": sum(blank(row.get("machine_name")) for row in data["wip"]),
        "wip_rows_without_start_time": sum(blank(row.get("start_time")) for row in data["wip"]),
        "route_rows_with_unregistered_machine": sum(
            not blank(row.get("machine_name")) and str(row["machine_name"]) not in devices
            for row in data["plan_machine"]),
    }


def build_report(client, full_scan=False, page_size=500, max_pages=1000):
    report = {"started_at_utc": timestamp(), "mode": "full_scan" if full_scan else "overview",
              "contains_raw_records": False, "interfaces": {}}
    data = {}
    for action in ACTIONS:
        try:
            item, rows = inspect_action(client, action, full_scan, page_size, max_pages)
            report["interfaces"][action], data[action] = item, rows
        except ApiError as exc:
            report["interfaces"][action] = {"status": "error", "message": exc.server_message or str(exc),
                                              "code": exc.status}
            if exc.status == 401:
                break
    complete = (len(data) == len(ACTIONS) and full_scan and all(
        item.get("pagination_complete") for item in report["interfaces"].values()))
    if complete:
        report["cross_checks"] = cross_checks(data)
    report["all_interfaces_scanned_completely"] = bool(complete)
    report["finished_at_utc"] = timestamp()
    report["notes"] = [
        "total 是各接口查询范围内的条数，不代表公司全部订单或全部历史批次。",
        "overview 的字段与缺失统计只基于每接口最多 1 行；空表无法验证实际字段。",
        "full_scan 会把生产记录读入内存用于统计，但不会保存或打印原始记录。",
        "接口没有快照版本号；即使条数一致，也不能证明跨接口或跨页数据时间一致。",
    ]
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="完整接口根地址，结尾为 /aps")
    parser.add_argument("--token-env", default="RTD_MES_TOKEN", help="存放 Token 的环境变量名")
    parser.add_argument("--prompt-token", action="store_true", help="隐藏输入 Token，不写命令行")
    parser.add_argument("--full-scan", action="store_true", help="分页读取全部记录，仅输出统计")
    parser.add_argument("--page-size", type=int, default=500)
    parser.add_argument("--max-pages", type=int, default=1000, help="每接口分页上限")
    parser.add_argument("--timeout", type=float, default=30, help="单次 HTTP 超时秒数，至少 30")
    parser.add_argument("--output", type=Path, help="可选：把 JSON 统计报告另存到一个新文件")
    args = parser.parse_args(argv)
    if not 1 <= args.page_size <= 2000 or args.max_pages < 1 or not math.isfinite(args.timeout) or args.timeout < 30:
        parser.error("page-size 需为 1..2000，max-pages 需为正数，timeout 需至少 30 秒。")
    if args.prompt_token:
        token = getpass.getpass("MES APS Token（输入不显示）: ")
    else:
        # 联调用开发密钥，仅限本地工具；文件不应提交到公共仓库。
        token = os.getenv(args.token_env, "") or "huada-aps-dev-token"
    if not token.strip():
        parser.error("缺少 Token：使用 --prompt-token，或设置指定环境变量。尚未发送请求。")
    if "\r" in token or "\n" in token:
        parser.error("Token 不能包含换行。")
    try:
        client = Client(args.base_url, token, args.timeout)
        report = build_report(client, args.full_scan, args.page_size, args.max_pages)
        text = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("w", encoding="utf-8") as stream:
                stream.write(text + "\n")
        print(text)
    except (ValueError, OSError):
        print("配置无效或报告写入失败，请检查接口地址和输出位置。", file=sys.stderr)
        return 2
    failed = (len(report["interfaces"]) != len(ACTIONS) or any(
        item["status"] != "ok" or item.get("warnings")
        for item in report["interfaces"].values()))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
