# MES 接口数据诊断

独立脚本：`backend/inspect_mes_api.py`，仅需 Python 3.9+ 标准库。
它查询文档规定的五个只读接口，不启动 RTD，不修改 `storage`，不回写 MES。

## 先检查规模

在项目根目录运行（Windows PowerShell）：

```powershell
python -X utf8 backend/inspect_mes_api.py --base-url 'http://202.105.188.97:5090/small/html/newapi/aps' --prompt-token --output 'mes-overview.json'
```

Token 在终端隐藏输入，不需要发送到聊天，也不会写入报告。也可在运行环境设置
`RTD_MES_TOKEN` 后省略 `--prompt-token`。脚本不从项目其他文件寻找凭证。

默认每接口只请求第 1 页、每页 1 条，返回 MES 报告的总条数、这一行的字段和类型，
以及采集起止时间。报告不会保存或打印这一行的原始值。字段缺失和去重统计此时仅代表抽样，
不能用于判断全量数据质量。接口为空时只列预期字段，不能验证实际返回字段。

`total` 是该接口限定范围内的数量。例如 WIP 只统计 active/linestore 且数量大于 0 的批次，
priority 只覆盖这些批次关联的制造单，不代表公司全部历史订单。

若长地址返回 404，先确认部署路径；只有服务端已配置短链时才改用
`http://202.105.188.97:5090/newapi/aps`。脚本不会自动尝试其他路径。

## 再检查全量数据质量

```powershell
python -X utf8 backend/inspect_mes_api.py --base-url 'http://202.105.188.97:5090/small/html/newapi/aps' --prompt-token --full-scan --page-size 500 --output 'mes-full-profile.json'
```

全量模式会分页读取原始记录到内存，但只保存统计，不保存原始生产记录。可查看：

- 每接口总条数、实际读取条数、页数、分页是否完整。
- 字段缺失、空值、类型、数值范围、零值及负值条数。
- 设备、制造单、工艺路线、工站的去重数量和业务主键重复条数。
- 设备状态分布、WIP 设备/投产时间缺失条数。
- WIP 与流转批次的交集，以及当前 RTD 引擎会排除多少下一工站任务。
- 工艺设备映射引用未登记设备的记录数。

只有五个接口都成功读完且分页检查通过，才生成 `cross_checks`。这些检查证明的是分页读取情况，
接口没有统一快照版本号，无法证明五表来自同一时刻。
`numeric` 只统计 JSON 数值；数字字符串会在 `types` 中显示为 `str`。

默认超时 30 秒，每接口最多 1000 页；可用 `--timeout` 和 `--max-pages` 调整。
脚本不使用 `page_size=0`，以免一次全量请求被 max_rows 截断。遇到重复分页、提前结束、
total 改变或分页参数不一致会报告异常，不把本次数据声明为完整。
输出文件要求新文件名，以保留以前的诊断记录。

退出码：0 为检查完成；1 为接口失败或分页告警；2 为配置或输出错误。
overview 成功也会令 `all_interfaces_scanned_completely=false`，因为它只做少量抽样。

## 如何用于正式系统

先诊断并确认 MES 字段含义，再实现 MES 适配层。由 APS 后端在用户点击“同步 MES 数据”
或计划任务触发时拉取数据，校验通过后保存成一份新的排产快照。排产任务始终绑定该快照。
设备/批次展示和排产计算不应在每次页面刷新或分配任务时分别请求 MES。

当前适配重点：设备状态映射、芯片/双芯限制来源、缺失设备和时间的 WIP 分类、
当前工序与下一工序的任务关系、下一工序最早开工时间，以及快照一致性。
单纯改列名不足以得到有效排产结果。

## 本地验证

```powershell
python -B -X utf8 -m unittest discover -s backend -p 'test_inspect_mes_api.py' -v
```

验证使用模拟响应，不访问真实 MES，不读取正式生产数据。
