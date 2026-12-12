"""分页读取五个 MES APS 接口的全部可读数据并导出 Excel。

工作表：数据概览、字段统计，以及 5 张接口数据表。
读取失败的接口只保留表头；分页不完整但已读到数据的接口会保存并标注“部分读取”。
Token 只从环境变量或隐藏输入读取，不写入工作簿和日志。
"""
import argparse
import getpass
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from export_mes_excel import SHEETS, columns_for
from inspect_mes_api import (ACTIONS, ApiError, Client, FIELDS, cross_checks,
                             inspect_action)


ROOT = Path(__file__).resolve().parents[1]
CHINA = timezone(timedelta(hours=8))
ILLEGAL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
EXCEL_MAX_ROWS = 1048576
EXCEL_MAX_COLUMNS = 16384
EXCEL_MAX_TEXT = 32767

HEADER_FILL = PatternFill("solid", fgColor="243C5A")
HEADER_FONT = Font(name="Arial", size=11, bold=True, color="FFFFFF")
TITLE_FONT = Font(name="Arial", size=15, bold=True, color="243C5A")
SECTION_FONT = Font(name="Arial", size=12, bold=True, color="243C5A")
BODY_FONT = Font(name="Arial", size=11, color="172B42")
NOTE_FONT = Font(name="Arial", size=10, color="5B6B7C")
LEFT = Alignment(horizontal="left", vertical="center")
CENTER = Alignment(horizontal="center", vertical="center")
WRAP = Alignment(horizontal="left", vertical="center", wrap_text=True)
THIN = Side(style="thin", color="D9E2EC")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

STATUS_STYLE = {
    "成功": ("E6F4EA", "1E6B34"),
    "成功（无数据）": ("EEF1F4", "5B6B7C"),
    "部分读取": ("FFF4E5", "8A5300"),
    "读取失败": ("FCE8E6", "A52A24"),
}

NUMERIC_KEYS = {"uph", "qty", "priority"}
COLUMN_WIDTHS = {
    "process_plan": 42, "start_time": 27, "machine_name": 20, "lot_num": 24,
    "order_code": 20, "step_name": 14, "next_step": 14, "qty": 12,
    "uph": 14, "priority": 12, "machine_status": 14,
}

CROSS_LABELS = (
    ("wip_unique_lots", "WIP 去重批次数"),
    ("flow_unique_lots", "lot_flow 去重批次数"),
    ("lots_in_both_wip_and_flow", "两表共有批次"),
    ("flow_lots_with_next_step", "有下一工站的批次"),
    ("next_step_lots_existing_engine_would_exclude", "有下一工站且仍在 WIP 的批次"),
    ("flow_lots_missing_from_wip", "lot_flow 中缺失于 WIP 的批次"),
    ("wip_lots_missing_from_flow", "WIP 中缺失于 lot_flow 的批次"),
    ("wip_rows_without_machine", "WIP 无设备行数"),
    ("wip_rows_without_start_time", "WIP 无投产时间行数"),
    ("route_rows_with_unregistered_machine", "工艺路线引用未登记设备的行数"),
)


def now():
    # Excel 不接受带时区的 datetime；这里保存 UTC+8 墙上时间，表头已注明。
    return datetime.now(CHINA).replace(tzinfo=None)


def stamp():
    return now().strftime("%Y%m%d_%H%M%S")


def as_text(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = ILLEGAL_CHARS.sub("", text)
    if len(text) > EXCEL_MAX_TEXT:
        raise ValueError("字段超过 Excel 单元格文本上限。")
    return text


def set_cell(sheet, row, column, value):
    cell = sheet.cell(row=row, column=column)
    if value is None:
        cell.value = None
    elif isinstance(value, bool):
        cell.value = value
    elif isinstance(value, datetime):
        cell.value = value
        cell.number_format = "yyyy-mm-dd hh:mm:ss"
    elif isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("接口包含非有限数值。")
        cell.value = value
    else:
        cell.value = as_text(value)
        # 外部文本一律按文本保存，避免被 Excel 当作公式执行。
        if cell.data_type == "f":
            cell.data_type = "s"
    return cell


def parse_datetime(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def style_header(sheet, row, columns):
    for column in range(1, columns + 1):
        cell = sheet.cell(row=row, column=column)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = CENTER
        cell.border = BORDER
    sheet.row_dimensions[row].height = 28


def style_section(sheet, row, text, columns):
    cell = set_cell(sheet, row, 1, text)
    cell.font = SECTION_FONT
    cell.alignment = LEFT
    if columns > 1:
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=columns)
    sheet.row_dimensions[row].height = 24


def write_table(sheet, start_row, headers, rows, widths=None, wrap_columns=()):
    style_header(sheet, start_row, len(headers))
    for column, label in enumerate(headers, 1):
        set_cell(sheet, start_row, column, label)
    for offset, values in enumerate(rows, 1):
        for column, value in enumerate(values, 1):
            cell = set_cell(sheet, start_row + offset, column, value)
            cell.font = BODY_FONT
            cell.alignment = WRAP if column in wrap_columns else LEFT
            cell.border = BORDER
    if widths:
        for column, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(column)].width = width
    return start_row + len(rows)


def collect(client, page_size, max_pages, progress=None):
    items = {}
    data = {}
    started = now()
    for action in ACTIONS:
        try:
            profile, rows = inspect_action(client, action, True, page_size, max_pages)
            complete = profile["pagination_complete"]
            if complete:
                status = "成功" if rows else "成功（无数据）"
                note = ""
            elif rows:
                status = "部分读取"
                note = "分页不完整：" + "；".join(profile["warnings"] or ["读取条数与 total 不一致"])
            else:
                status = "读取失败"
                note = "分页不完整且没有读到记录：" + "；".join(
                    profile["warnings"] or ["读取条数与 total 不一致"])
            missing = [key for key in FIELDS[action]
                       if any(key not in row for row in rows)]
            if missing and status != "读取失败":
                suffix = "部分记录缺少字段，已留空：" + "、".join(missing)
                note = (note + "；" + suffix) if note else suffix
            item = {
                "status": status, "rows": rows,
                "reported_total": profile["reported_total_first"],
                "pages": profile["pages_fetched"], "code": 200, "note": note,
                "profile": profile, "started_at": None, "finished_at": None,
            }
            if status in ("成功", "成功（无数据）", "部分读取"):
                data[action] = rows
        except ApiError as exc:
            item = {
                "status": "读取失败", "rows": [], "reported_total": None,
                "pages": None, "code": exc.status, "note": str(exc),
                "profile": None, "started_at": None, "finished_at": None,
            }
        item["columns"] = columns_for(action, item["rows"])
        item["sheet_name"] = SHEETS[action][0]
        items[action] = item
        if progress:
            progress(action, item)
    return {"started_at": started, "finished_at": now(), "base_url": client.base_url}, items, data


def write_overview(workbook, meta, items, data):
    sheet = workbook.create_sheet("数据概览")
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.tabColor = "243C5A"
    columns = 9

    set_cell(sheet, 1, 1, "MES 接口实际数据与统计概览").font = TITLE_FONT
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=columns)
    sheet.row_dimensions[1].height = 30

    meta_rows = (
        ("采集开始（UTC+8）", meta["started_at"]),
        ("采集结束（UTC+8）", meta["finished_at"]),
        ("数据来源", meta["base_url"]),
        ("数据说明", "成功/部分读取的接口保留实际记录；读取失败仅保留表头。"),
    )
    for offset, (label, value) in enumerate(meta_rows, 3):
        set_cell(sheet, offset, 1, label).font = Font(name="Arial", size=11, bold=True, color="172B42")
        cell = set_cell(sheet, offset, 2, value)
        cell.font = BODY_FONT
        cell.alignment = LEFT
        sheet.merge_cells(start_row=offset, start_column=2, end_row=offset, end_column=columns)
        sheet.row_dimensions[offset].height = 22

    headers = ("工作表", "接口", "读取状态", "接口总条数", "导出条数",
               "读取页数", "字段数", "状态码", "说明")
    summary = []
    total_reported = 0
    all_reported = True
    total_rows = 0
    total_pages = 0
    for action in ACTIONS:
        item = items[action]
        reported = item["reported_total"]
        if isinstance(reported, int):
            total_reported += reported
        else:
            all_reported = False
        total_rows += len(item["rows"])
        total_pages += item["pages"] or 0
        summary.append((
            item["sheet_name"], action, item["status"], reported,
            len(item["rows"]), item["pages"], len(item["columns"]),
            item["code"], item["note"],
        ))
    last = write_table(sheet, 8, headers, summary,
                       widths=(27, 20, 14, 14, 12, 12, 10, 10, 55), wrap_columns=(9,))
    for row in range(9, last + 1):
        status = sheet.cell(row=row, column=3).value
        fill, color = STATUS_STYLE.get(status, ("FFFFFF", "172B42"))
        cell = sheet.cell(row=row, column=3)
        cell.fill = PatternFill("solid", fgColor=fill)
        cell.font = Font(name="Arial", size=11, bold=True, color=color)
        cell.alignment = CENTER
        sheet.row_dimensions[row].height = 42

    total_row = last + 1
    totals = ("合计", "", "", total_reported if all_reported else "—",
              total_rows, total_pages, "", "", "")
    for column, value in enumerate(totals, 1):
        cell = set_cell(sheet, total_row, column, value)
        cell.font = Font(name="Arial", size=11, bold=True, color="172B42")
        cell.fill = PatternFill("solid", fgColor="EEF1F4")
        cell.border = BORDER
        cell.alignment = CENTER if column != 1 else LEFT
    for column in (4, 5, 6):
        sheet.cell(row=total_row, column=column).number_format = "#,##0"

    row = total_row + 2
    style_section(sheet, row, "跨接口一致性检查（五个接口均完整读取时生成）", columns)
    row += 1
    complete = (len(data) == len(ACTIONS)
                and all(items[action]["profile"]
                        and items[action]["profile"]["pagination_complete"]
                        for action in ACTIONS))
    if complete:
        checks = cross_checks(data)
        check_rows = [(label, checks[key]) for key, label in CROSS_LABELS]
        for label, value in check_rows:
            set_cell(sheet, row, 1, label).font = BODY_FONT
            cell = set_cell(sheet, row, 2, value)
            cell.font = BODY_FONT
            cell.number_format = "#,##0"
            cell.alignment = LEFT
            row += 1
    else:
        set_cell(sheet, row, 1, "存在部分读取或失败接口，本次不生成跨接口检查。").font = NOTE_FONT
        row += 1

    row += 1
    style_section(sheet, row, "设备状态分布", columns)
    row += 1
    machine_profile = items["machine"]["profile"]
    if machine_profile and machine_profile.get("machine_status_counts"):
        distribution = machine_profile["machine_status_counts"]
        for label in ("可用", "停机", "锁定", "其他或缺失"):
            set_cell(sheet, row, 1, label).font = BODY_FONT
            cell = set_cell(sheet, row, 2, distribution.get(label, 0))
            cell.font = BODY_FONT
            cell.number_format = "#,##0"
            row += 1
    else:
        set_cell(sheet, row, 1, "machine 接口未完整读取，无法统计。").font = NOTE_FONT
        row += 1

    row += 1
    style_section(sheet, row, "分页与读取告警", columns)
    row += 1
    warnings = []
    for action in ACTIONS:
        profile = items[action]["profile"]
        for warning in (profile["warnings"] if profile else []):
            warnings.append("%s：%s" % (action, warning))
        if items[action]["status"] == "读取失败" and not (profile and profile["warnings"]):
            warnings.append("%s：%s" % (action, items[action]["note"]))
    if not warnings:
        warnings = ["无分页告警。"]
    for warning in warnings:
        cell = set_cell(sheet, row, 1, warning)
        cell.font = NOTE_FONT
        cell.alignment = WRAP
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=columns)
        sheet.row_dimensions[row].height = 22
        row += 1

    row += 1
    notes = (
        "total 是各接口查询范围内的条数，不代表公司全部订单或全部历史批次。",
        "接口没有统一快照版本号；采集时间不代表五张表来自同一事务快照。",
        "本文件包含 MES 原始生产记录，请按生产数据管理要求保存和传递。",
        "本文件为接口数据导出，尚未转换为 RTD 可直接排产的数据集。",
    )
    for note in notes:
        cell = set_cell(sheet, row, 1, note)
        cell.font = NOTE_FONT
        cell.alignment = WRAP
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=columns)
        sheet.row_dimensions[row].height = 22
        row += 1
    sheet.freeze_panes = "A9"


def write_field_stats(workbook, items):
    sheet = workbook.create_sheet("字段统计")
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.tabColor = "5B8FF9"
    headers = ("工作表", "接口", "完整性", "字段", "缺失字段行数", "空值行数",
               "类型分布", "数值条数", "最小值", "最大值", "零值行数", "负值行数")
    rows = []
    for action in ACTIONS:
        item = items[action]
        profile = item["profile"]
        if not profile:
            continue
        if profile["pagination_complete"]:
            completeness = "完整"
        elif item["rows"]:
            completeness = "部分"
        else:
            continue
        fields = list(FIELDS[action])
        fields += [name for name in profile["fields"] if name not in fields]
        for name in fields:
            stats = profile["fields"].get(name, {})
            numeric = stats.get("numeric", {})
            types = stats.get("types", {})
            rows.append((
                item["sheet_name"], action, completeness, name,
                stats.get("missing_key_rows", 0), stats.get("empty_value_rows", 0),
                "，".join("%s:%s" % (key, value) for key, value in sorted(types.items())),
                numeric.get("count", ""), numeric.get("min", ""),
                numeric.get("max", ""), numeric.get("zero_rows", ""),
                numeric.get("negative_rows", ""),
            ))
    last = write_table(sheet, 1, headers, rows,
                       widths=(27, 20, 10, 18, 14, 12, 26, 10, 12, 12, 10, 10))
    for row in range(2, last + 1):
        for column in (5, 6, 8, 9, 10, 11, 12):
            sheet.cell(row=row, column=column).number_format = "#,##0"
    if not rows:
        set_cell(sheet, 2, 1, "没有可统计的完整或部分读取接口。").font = NOTE_FONT
    sheet.freeze_panes = "A2"
    if rows:
        sheet.auto_filter.ref = "A1:L%d" % last
    return last


def write_data_sheet(workbook, action, item):
    sheet = workbook.create_sheet(item["sheet_name"])
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.tabColor = "7CB5EC"
    columns = item["columns"]
    if len(columns) > EXCEL_MAX_COLUMNS:
        raise ValueError("数据列数超过 Excel 上限。")
    if len(item["rows"]) + 1 > EXCEL_MAX_ROWS:
        raise ValueError("数据行数超过 Excel 上限。")
    for column, (key, label) in enumerate(columns, 1):
        cell = set_cell(sheet, 1, column, label)
        sheet.column_dimensions[get_column_letter(column)].width = COLUMN_WIDTHS.get(key, 20)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = CENTER
        cell.border = BORDER
    sheet.row_dimensions[1].height = 28
    for row_index, record in enumerate(item["rows"], 2):
        for column, (key, _) in enumerate(columns, 1):
            value = record.get(key)
            cell = set_cell(sheet, row_index, column, value)
            cell.font = BODY_FONT
            if key in NUMERIC_KEYS and isinstance(value, (int, float)) and not isinstance(value, bool):
                cell.number_format = "#,##0.00" if isinstance(value, float) and not value.is_integer() else "#,##0"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif key == "start_time" and isinstance(value, str):
                parsed = parse_datetime(value)
                if parsed is not None:
                    cell.value = parsed
                    cell.number_format = "yyyy-mm-dd hh:mm:ss"
                cell.alignment = LEFT
            else:
                cell.alignment = LEFT
    sheet.freeze_panes = "A2"
    if item["rows"]:
        sheet.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(columns)), len(item["rows"]) + 1)


def build_workbook(meta, items, data, output):
    workbook = Workbook()
    workbook.remove(workbook.active)
    write_overview(workbook, meta, items, data)
    write_field_stats(workbook, items)
    for action in ("machine", "plan_machine", "wip", "priority", "lot_flow"):
        write_data_sheet(workbook, action, items[action])
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://202.105.188.97:5090/small/html/newapi/aps")
    parser.add_argument("--prompt-token", action="store_true", help="隐藏输入 MES Token")
    parser.add_argument("--token-env", default="RTD_MES_TOKEN")
    parser.add_argument("--page-size", type=int, default=500)
    parser.add_argument("--max-pages", type=int, default=1000)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--output", type=Path,
                        help="输出 .xlsx 路径；默认 outputs/mes/MES实际数据_时间.xlsx")
    args = parser.parse_args(argv)
    if not 1 <= args.page_size <= 2000 or args.max_pages < 1 or not math.isfinite(args.timeout) or args.timeout < 30:
        parser.error("page-size 需为 1..2000，max-pages 需为正数，timeout 需至少 30 秒。")
    output = args.output or ROOT / "outputs/mes" / ("MES实际数据_" + stamp() + ".xlsx")
    if output.suffix.lower() != ".xlsx" or output.exists():
        parser.error("output 必须是新的 .xlsx 文件路径，不覆盖现有文件。")
    if args.prompt_token:
        token = getpass.getpass("MES APS Token（输入不显示）: ")
    else:
        # 联调用开发密钥，仅限本地工具；文件不应提交到公共仓库。
        token = os.getenv(args.token_env, "") or "huada-aps-dev-token"
    token = token.strip()
    if not token or "\r" in token or "\n" in token:
        parser.error("缺少有效 Token；使用 --prompt-token 或设置指定环境变量。")
    try:
        client = Client(args.base_url, token, args.timeout)
        meta, items, data = collect(
            client, args.page_size, args.max_pages,
            lambda action, item: print("%s: %s，导出 %s 条" %
                                       (action, item["status"], len(item["rows"])), flush=True))
        build_workbook(meta, items, data, output.resolve())
    except (ValueError, OSError) as exc:
        print(str(exc).replace(token, "[REDACTED]"), file=sys.stderr)
        return 2
    print("Excel 已生成：" + str(output.resolve()))
    print(json.dumps({
        "sheets": [items[action]["sheet_name"] for action in ACTIONS],
        "rows": {action: len(items[action]["rows"]) for action in ACTIONS},
    }, ensure_ascii=False))
    failed = sum(item["status"] not in ("成功", "成功（无数据）")
                 for item in items.values())
    if failed:
        print("%s 个接口未完整读取，详情见“数据概览”。" % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
