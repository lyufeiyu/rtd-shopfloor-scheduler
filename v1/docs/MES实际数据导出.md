# MES 实际数据导出

`backend/export_mes_excel.py` 读取五个 MES 接口的所有分页，生成一个含五张业务表和
“读取状态”的 Excel 文件。原有 `inspect_mes_api.py` 继续用于规模和质量诊断。

## 运行

在项目根目录的 PowerShell 中运行：

```powershell
python -X utf8 backend/export_mes_excel.py --prompt-token
```

在提示处输入双方约定的 MES APS Token，输入不显示。Token 不写入代码、Excel 或日志。
也可设置进程环境变量 `RTD_MES_TOKEN` 后省略 `--prompt-token`。
默认请求长路径 `http://202.105.188.97:5090/small/html/newapi/aps`；如需更换，指定 `--base-url`。

默认文件保存在项目 `outputs/mes/` 目录，文件名含 UTC+8 的日期和时间。
也可指定输出路径（不覆盖已有文件）：

```powershell
python -X utf8 backend/export_mes_excel.py --prompt-token --output 'outputs/MES实际数据.xlsx'
```

## 导出规则

| 接口 | Excel 工作表 |
|---|---|
| machine | 3-设备表 |
| plan_machine | 5-工艺路线-设备表 |
| wip | 6-WIP在制表 |
| priority | 7-优先级 |
| lot_flow | 8-制造单批次流转表 |

- 表头使用文档对应的中文字段名；接口额外返回的字段保留原名并追加为列。
- 保留实际记录、重复行和零值；缺失字段或 null 为空，不补造业务值。
- 接口失败时该工作表仅保留表头，其他工作表继续读取。
- 某页失败、分页提前结束、重复分页、total 改变或达到页数上限时，也将整张表留空，
  避免把部分结果当完整数据。原因在“读取状态”中记录。
- 全部接口都失败时仍生成含五张表头的 Excel，并记录各表失败状态。
- 规范的投产时间保存为可排序的 Excel 日期时间；其他无法识别的日期保留原字符串。
- 所有接口文本均按文本写入，不执行其中的公式。
- 不修改 RTD 正式 storage；这份导出尚未适配芯片限制、设备状态及下一工站排产逻辑，
  不能直接当作完整 RTD 排产数据集。

“读取状态”记录接口来源、UTC+8 采集起止时间、总条数、导出条数、读取页数、状态码和说明。
接口没有统一快照版本，不能保证跨接口、跨页数据来自同一时刻。
日志仅打印状态和条数；Excel 包含用户请求的实际生产记录。

## 参数和运行环境

默认每页 500 条，每接口最多 1000 页，单次请求超时 30 秒。
可通过 `--page-size`（1..2000）、`--max-pages`、`--timeout` 调整。

采集部分使用 Python 3.9+ 标准库；Excel 写入器为同目录的 `export_mes_workbook.mjs`，
默认自动使用本机 Codex 自带的 Node 和 `@oai/artifact-tool`。两个脚本需放在一起。
如果更换电脑或运行环境，可通过 `--node`、`--node-modules` 指定运行路径，或设置
`RTD_EXPORT_NODE`、`RTD_EXPORT_NODE_MODULES`。

`--preview-dir` 可输出各表前几行的 PNG，供需要时核对版式；默认不生成预览。
退出码 0：全部接口读取成功；1：Excel 已生成，但有失败表；2：配置或文件导出失败。

## 验证

```powershell
python -B -X utf8 -m unittest discover -s backend -p 'test_*mes*.py' -v
```

单元测试使用模拟接口，不读取真实数据。正式导出使用指定的真实 MES 接口。
