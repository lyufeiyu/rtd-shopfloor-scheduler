"""分页读取五个 MES APS 接口的实际数据并导出 Excel；失败的表只保留表头。"""
import argparse
from datetime import datetime, timedelta, timezone
import getpass
import json
import math
import os
from pathlib import Path
import subprocess
import sys

from inspect_mes_api import ACTIONS, ApiError, Client, FIELDS, inspect_action


ROOT = Path(__file__).resolve().parents[1]
SHEETS = {
    "machine": ("3-设备表", ("设备名", "设备产能UPH", "设备状态")),
    "plan_machine": ("5-工艺路线-设备表", ("工艺路线", "工站", "设备")),
    "priority": ("7-优先级", ("制造单号", "优先级")),
    "wip": ("6-WIP在制表", ("制造单号", "批次", "设备", "工站", "工艺路线", "投产时间", "数量")),
    "lot_flow": ("8-制造单批次流转表", ("制造单号", "批次", "数量", "工艺路线", "已完成工站", "下一工站")),
}
SHEET_ORDER = ("machine", "plan_machine", "wip", "priority", "lot_flow")
CHINA = timezone(timedelta(hours=8))


def now():
    return datetime.now(CHINA).isoformat(timespec="seconds")


def columns_for(action, rows):
    mapping = list(zip(FIELDS[action], SHEETS[action][1]))
    known = set(FIELDS[action])
    extra = sorted({key for row in rows for key in row} - known)
    return mapping + [(key, key) for key in extra]


def collect_data(client, page_size=500, max_pages=1000, progress=None):
    """只有完整读取的接口写入数据；单个失败不影响其他工作表。"""
    result = {"started_at": now(), "base_url": client.base_url, "interfaces": {}}
    for action in ACTIONS:
        started = now()
        try:
            profile, rows = inspect_action(client, action, True, page_size, max_pages)
            if not profile["pagination_complete"]:
                raise ApiError("分页未完整读取：" + "；".join(profile["warnings"]))
            # 缺失字段保留为空；以单独的提示说明，不凭空补充业务值。
            missing_fields = [key for key in FIELDS[action]
                              if any(key not in row for row in rows)]
            note = "部分记录缺少字段，已留空：" + "、".join(missing_fields) if missing_fields else ""
            item = {"status": "成功" if rows else "成功（无数据）", "rows": rows,
                    "reported_total": profile["reported_total_first"],
                    "pages": profile["pages_fetched"], "code": 200, "note": note}
        except ApiError as exc:
            item = {"status": "读取失败", "rows": [], "reported_total": None,
                    "pages": None, "code": exc.status, "note": str(exc)}
        item.update(started_at=started, finished_at=now(),
                    sheet_name=SHEETS[action][0], columns=columns_for(action, item["rows"]))
        result["interfaces"][action] = item
        if progress:
            progress(action, item)
    result["finished_at"] = now()
    return result


def resolve_runtime(node=None, modules=None):
    """默认复用当前电脑 Codex 的工作区依赖；其他位置可显式指定。"""
    runtime = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node"
    node = Path(node or os.environ.get("RTD_EXPORT_NODE") or runtime / "bin/node.exe")
    modules = Path(modules or os.environ.get("RTD_EXPORT_NODE_MODULES") or runtime / "node_modules")
    if not node.is_file() or not (modules / "@oai/artifact-tool/package.json").is_file():
        raise ValueError("未找到 Excel 导出运行环境；用 --node 和 --node-modules 指定 Node 和工作区依赖路径。")
    return node.resolve(), modules.resolve()


def write_workbook(data, output, node, modules, preview_dir=None):
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError("输出文件已存在，请使用新文件名。")
    output.parent.mkdir(parents=True, exist_ok=True)
    args = [str(node), str(Path(__file__).with_name("export_mes_workbook.mjs")),
            "--node-modules", str(modules), "--output", str(output)]
    if preview_dir:
        args.extend(["--preview-dir", str(Path(preview_dir).resolve())])
    run = subprocess.run(args, input=json.dumps(data, ensure_ascii=False, allow_nan=False),
                         encoding="utf-8", capture_output=True, check=False)
    if run.returncode:
        # 不输出 Node 的原始堆栈或输入数据。
        raise RuntimeError("Excel 写入或验证失败；请检查文件路径、占用情况及导出运行环境。")
    # Excel 库可能先打印导出诊断路径，写入器最后一行才是结构化结果。
    try:
        return json.loads(run.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError("Excel 写入器未返回有效的完成状态，请检查输出文件。") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://202.105.188.97:5090/small/html/newapi/aps")
    parser.add_argument("--prompt-token", action="store_true", help="隐藏输入 MES Token")
    parser.add_argument("--token-env", default="RTD_MES_TOKEN")
    parser.add_argument("--page-size", type=int, default=500)
    parser.add_argument("--max-pages", type=int, default=1000)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--output", type=Path, help="输出 .xlsx 路径；默认 outputs/mes/ 下按时间命名")
    parser.add_argument("--node", help="可选：指定 Node 可执行文件")
    parser.add_argument("--node-modules", help="可选：指定包含 @oai/artifact-tool 的依赖目录")
    parser.add_argument("--preview-dir", type=Path, help="可选：输出各表前几行的 PNG 预览以便核对")
    args = parser.parse_args(argv)
    if not 1 <= args.page_size <= 2000 or args.max_pages < 1 or not math.isfinite(args.timeout) or args.timeout < 30:
        parser.error("page-size 需为 1..2000，max-pages 需为正数，timeout 需至少 30 秒。")
    output = args.output or ROOT / "outputs/mes" / ("MES实际数据_" + datetime.now(CHINA).strftime("%Y%m%d_%H%M%S") + ".xlsx")
    if output.suffix.lower() != ".xlsx" or output.exists():
        parser.error("output 必须是新的 .xlsx 文件路径，不覆盖现有文件。")
    try:
        node, modules = resolve_runtime(args.node, args.node_modules)
    except ValueError as exc:
        parser.error(str(exc))
    token = getpass.getpass("MES APS Token（输入不显示）: ") if args.prompt_token else os.getenv(args.token_env, "")
    token = token.strip()
    if not token or "\r" in token or "\n" in token:
        parser.error("缺少有效 Token；使用 --prompt-token 或设置指定环境变量。")
    try:
        client = Client(args.base_url, token, args.timeout)
        data = collect_data(client, args.page_size, args.max_pages,
                            lambda action, item: print("%s: %s，导出 %s 条" %
                                                       (action, item["status"], len(item["rows"])), flush=True))
        summary = write_workbook(data, output, node, modules, args.preview_dir)
    except (ValueError, OSError, RuntimeError) as exc:
        print(str(exc).replace(token, "[REDACTED]"), file=sys.stderr)
        return 2
    print("Excel 已生成：" + str(output.resolve()))
    print(json.dumps(summary, ensure_ascii=False))
    failed = sum(item["status"] == "读取失败" for item in data["interfaces"].values())
    if failed:
        print("%s 个接口读取失败，对应表仅保留表头；详情见“读取状态”。" % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
