# RTD · APS 排产系统与 MES 对接接口文档

> **文档说明**：本文档用于指导客户签约交付阶段 **APS 排产系统与客户现场 MES / EAP 系统** 的标准接口对接。系统在本地演示阶段使用「模拟沙箱」数据源；上线对接时，只需按本规范实现以下接口并在工作台配置 MES 地址与鉴权密钥，即可无缝切换为现场实盘数据。

---

## 一、对接总览与数据清单

### 1.1 系统所需完整数据域
为支撑多封装混线排程、动态异常重排、设备实时看板与影响范围评估，APS 系统需要从 MES/EAP 获取以下 **7 类输入数据**，并向 MES 回写 **1 类派工结果**：

| 序号 | 数据域 | 方向 | 同步频率 | 说明 |
| :---: | :--- | :---: | :---: | :--- |
| **1** | **设备台账与实时运行状态** | MES → APS | 实时 / 1~5 分钟 | 设备编号、所属工站、运行/空闲/故障状态、当前在制批次、进度百分比 |
| **2** | **设备 UPH 与班次实际产能** | MES/EAP → APS | 按班次 / 每日 | 设备对应各封装/工艺的理论 UPH、12h（或外协 24h）实际产能 |
| **3** | **工艺路线与拆批规则** | MES/ERP → APS | 按需 / 每日 | 封装规格、工序顺序（DB→WB→MD→OVEN→TP→CP→TS）、拆批上限 |
| **4** | **封装切换换型矩阵** | MES → APS | 按需 | 同工站同机台切换不同封装规格所需的换模/洗机时间（分钟） |
| **5** | **客户订单与制造单池** | ERP/MES → APS | 5~15 分钟 | 客户订单号（`SO`）、制造单号（`MO`）、数量、发料时间、交期、急单标记 |
| **6** | **WIP 在制与批次流转状态** | MES → APS | 1~5 分钟 | 已拆分的制造单批次（`MO-xxx-001`）、当前机台、投产时间、剩余数量 |
| **7** | **计划保养（PM）与停机窗口** | MES/EAM → APS | 15~30 分钟 | 计划保养起止时间、突发故障停机及预计恢复时间 |
| **8** | **生产实绩与执行偏差回传** | MES → APS | 5~15 分钟 | 批次实际进站/出站时间、实绩数量与执行状态（支撑偏差看板与滚动重排） |
| **9** | **排产派工队列回写** | APS → MES | 人工确认发布时 | 锁定后的机台派工顺序、预计开工/完工时间、换型标识 |

---

## 二、通用通信约定

- **协议与编码**：`HTTP/HTTPS + JSON`，统一使用 `UTF-8` 编码，时间字段统一为 `YYYY-MM-DDTHH:MM:SS`（北京时间 `UTC+8`）。
- **鉴权方式**：请求头携带 `X-APS-Token: <约定密钥>`。
- **统一响应外层结构**：
  ```json
  {
    "status": 200,
    "message": "ok",
    "snapshot_time": "2026-12-12T08:00:00",
    "total": 43,
    "result": []
  }
  ```

---

## 三、MES → APS 数据拉取接口明细

### 3.1 设备台账与实时运行状态 `GET /api/mes/aps/machines`
用于驱动 APS 设备台账实时看板（运行中/空闲/故障中、当前加工批次、实时进度条）及资质校验。

**返回字段说明**：
| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `machine_id` | string | 是 | 设备唯一编号，如 `DB01`、`WB06` |
| `station` | string | 是 | 所属工站：`DB`/`WB`/`MD`/`OVEN`/`TP`/`CP`/`TS` |
| `status` | string | 是 | `运行中` / `空闲` / `故障中` / `锁定` |
| `qualified_packages` | string[] | 是 | 该设备具备加工资质的封装列表 |
| `current_lot_id` | string | 否 | 当前正在加工的制造单批次号（`运行中` 时必填） |
| `current_package` | string | 否 | 当前加工封装规格 |
| `progress_pct` | number | 否 | 当前批次加工进度百分比（`0~100`，可由已加工数/总数量计算） |
| `estimated_finish` | string | 否 | 当前在制批次预计完工时间 |
| `batch_capacity` | number | 否 | 合批容量（普通机台为 `1`，`OVEN` 烘箱可为 `4`） |

**响应示例**：
```json
{
  "status": 200,
  "message": "ok",
  "snapshot_time": "2026-12-12T08:00:00",
  "result": [
    {
      "machine_id": "DB01",
      "station": "DB",
      "status": "运行中",
      "qualified_packages": ["SOT-23-13R", "TO-220CM", "QFN-48", "SOP-16"],
      "current_lot_id": "MO2612-901-001",
      "current_package": "SOT-23-13R",
      "progress_pct": 63,
      "estimated_finish": "2026-12-12T08:45:00",
      "batch_capacity": 1
    }
  ]
}
```

---

### 3.2 设备 UPH 与实际产能接口 `GET /api/mes/aps/machine-uph`
支持同时下发设备理论最大 UPH 与考虑 OEE/损耗后的班次实际产能（APS 按实际产能折算排程工时）。**DB 工站按 `单芯工艺`/`双芯工艺` 维度配置，WB 工站按 `焊线1`~`焊线6` 维度配置**，其他工站按封装或标准工艺配置；对于具体设备不支持的工艺，可通过 `supported: false` 标记为“不支持/不可用”。

**返回字段说明**：
| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `machine_id` | string | 是 | 设备编号 |
| `process_key` | string | 是 | 工艺键：DB 填 `单芯工艺`/`双芯工艺`；WB 填 `焊线1`~`焊线6`；其余填封装规格 |
| `supported` | boolean | 是 | 是否支持该工艺（`false` 表示不支持/不可用，排产禁止分配） |
| `theoretical_uph` | number | 否 | 理论最大 UPH（只/小时，`supported=true` 时必填） |
| `actual_shift_cap` | number | 否 | 实际班次产能（只/班；厂内 12 小时，TP 外协 24 小时） |
| `shift_hours` | number | 是 | 班次小时数（`12` 或 `24`） |

**另外：APS 侧已预留 EAP / 数采网关主动上报接口**：
- **端点**：`POST /api/v2/machines/uph/collect`
- **请求体示例**：
  ```json
  {
    "source": "EAP-Gateway",
    "records": [
      {
        "machine_id": "DB01",
        "process_key": "单芯工艺",
        "supported": true,
        "theoretical_uph": 45000,
        "actual_shift_cap": 300000
      },
      {
        "machine_id": "WB01",
        "process_key": "焊线5",
        "supported": false
      }
    ]
  }
  ```

---

### 3.3 工艺路线与拆批规则接口 `GET /api/mes/aps/routings`
用于支持多封装混线排产及按封装配置单批拆批上限。

**返回字段说明**：
| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `package` | string | 是 | 封装规格，如 `SOT-23-13R`、`QFN-48` |
| `steps` | string[] | 是 | 工艺路线工站序列，如 `["DB","WB","MD","TP","CP","TS"]` |
| `lot_size` | number | 是 | 单批拆批上限（只/批）；制造单数量 ≤ 该值时不拆批 |

---

### 3.4 封装切换换型矩阵接口 `GET /api/mes/aps/setup-matrix`
用于提供同机台切换不同封装时的换模/洗机/调机标准耗时（推荐 20~40 分钟）。

```json
{
  "status": 200,
  "result": [
    { "from": "SOT-23-13R", "to": "TO-220CM", "minutes": 30 },
    { "from": "SOT-23-13R", "to": "QFN-48", "minutes": 35 }
  ]
}
```

---

### 3.5 客户订单与制造单接口 `GET /api/mes/aps/orders`
体现 **客户订单（1）→ 制造单（N）** 的一对多关系。

**返回字段说明**：
| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `sales_order` | string | 是 | 客户订单号，如 `SO261201` |
| `order_code` | string | 是 | 制造单号，如 `MO2612-001` |
| `customer` | string | 否 | 客户名称 |
| `package` | string | 是 | 对应封装规格（如 `SOT-23-13R`） |
| `db_process` | string | 是 | DB 固晶工艺要求：`单芯工艺` / `双芯工艺`（同封装可不同） |
| `wb_process` | string | 是 | WB 焊线工艺要求：`焊线1` ~ `焊线6`（同封装可不同） |
| `qty` | number | 是 | 制造单计划总数量（只） |
| `release_time` | string | 是 | 下单/发料最早就绪时间 |
| `due_time` | string | 是 | 承诺交期 |
| `priority` | number | 是 | 优先级数值（越大越优先） |
| `is_rush` | boolean | 否 | 是否急单（`true` / `false`） |

---

### 3.6 WIP 在制与批次流转接口 `GET /api/mes/aps/wip-lots`
用于同步快照时刻已在制或已拆分的制造单批次（格式如 `MO2612-001-001`），防止对已完工工序重复排产。

**返回字段说明**：
| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `lot_id` | string | 是 | 制造单批次号，如 `MO2612-001-001` |
| `order_code` | string | 是 | 所属制造单号 |
| `package` | string | 是 | 封装规格 |
| `current_station` | string | 是 | 当前所在工站 |
| `machine_id` | string | 否 | 当前上机设备（待进站排队时为空） |
| `qty` | number | 是 | 当前批次剩余数量 |
| `start_time` | string | 否 | 上机投产时间 |
| `completed_steps` | string[] | 否 | 已完工工站列表 |

---

### 3.7 设备计划保养与异常窗口接口 `GET /api/mes/aps/pm-windows`
```json
{
  "status": 200,
  "result": [
    {
      "machine_id": "DB03",
      "start": "2026-12-13T02:00:00",
      "end": "2026-12-13T04:00:00",
      "reason": "例行保养 (PM)"
    }
  ]
}
```

---

### 3.8 生产实绩与计划偏差回传接口 `GET /api/mes/aps/actual-executions`
用于驱动 APS **「执行偏差看板（Plan vs Actual）」**，对比排产计划与 MES 实际进出站报工时间，并在偏差超过阈值（如 >30 分钟）时触发滚动重排。

**返回字段说明**：
| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `lot_id` | string | 是 | 制造单批次号，如 `MO2612-001-001` |
| `order_code` | string | 是 | 所属制造单号 |
| `station` | string | 是 | 执行工站 |
| `machine_id` | string | 是 | 实际加工设备编号 |
| `actual_start` | string | 是 | MES 实际进站开工时间（`YYYY-MM-DDTHH:MM:SS`） |
| `actual_end` | string | 否 | MES 实际出站完工时间（未完工时可空） |
| `actual_qty` | number | 是 | 实际完工/在制数量 |
| `exec_status` | string | 是 | `已完成` / `加工中` / `异常挂起` |

**响应示例**：
```json
{
  "status": 200,
  "message": "ok",
  "snapshot_time": "2026-12-12T12:00:00",
  "result": [
    {
      "lot_id": "MO2612-001-001",
      "order_code": "MO2612-001",
      "station": "DB",
      "machine_id": "DB02",
      "actual_start": "2026-12-12T08:35:00",
      "actual_end": "2026-12-12T10:50:00",
      "actual_qty": 100000,
      "exec_status": "已完成"
    }
  ]
}
```

---

## 四、APS → MES 排产结果回写接口（闭环下发）

调度员在 APS 工作台审核并锁定方案后，通过以下接口将机台派工队列推送至客户 MES：

- **端点**：`POST /api/mes/aps/dispatch-plan`
- **请求体示例**：
  ```json
  {
    "plan_id": "plan_8a12f3c0",
    "published_at": "2026-12-12T08:15:00",
    "strategy": "balanced",
    "tasks": [
      {
        "sales_order": "SO261201",
        "order_code": "MO2612-001",
        "lot_id": "MO2612-001-001",
        "package": "SOT-23-13R",
        "station": "DB",
        "machine_id": "DB02",
        "qty": 100000,
        "setup_minutes": 0,
        "process_minutes": 240,
        "planned_start": "2026-12-12T08:00:00",
        "planned_end": "2026-12-12T12:00:00",
        "pinned": true
      }
    ]
  }
  ```

---

## 五、与客户 MES 系统完整对接操作指南（实施手册）

当客户购买本系统后，按照以下 **5 个阶段** 即可完成从「本地沙箱演示」到「客户现场 MES 实盘运行」的对接落地：

### 第 1 步：网络打通与鉴权约定
1. **部署位置**：建议将 APS 服务部署在客户厂内局域网或 MES 同网段服务器（Windows / Linux / macOS 均可），确保 APS 服务器可访问客户 MES HTTP 服务端口。
2. **约定密钥**：双方约定一个高强度密钥（如 `aps_prod_2026_xxxx`），MES 侧配置在接口鉴权白名单中，所有请求均通过请求头 `X-APS-Token` 校验，**不走 MES 登录态 Session/Cookie**。

### 第 2 步：MES 侧接口开发与数据口径对齐
客户 MES 开发人员只需按本文档 **第 3 节** 实现 8 个只读查询接口（建议基于只读数据库视图封装，不写入 MES 业务表），重点核对以下 **4 个容易出错的数据口径**：
1. **时间格式统一**：全部采用 `YYYY-MM-DDTHH:MM:SS`（北京时间 UTC+8），无数据或未开工留空字符串 `""`，不要填 `"-"` 或 `"0000-00-00"`。
2. **三层单据与工艺字段**：
   - `sales_order`（客户订单）与 `order_code`（制造单）为 1 对多关系；
   - 制造单必须明确提供 `package`（封装）、`db_process`（`单芯工艺`/`双芯工艺`）、`wb_process`（`焊线1`~`焊线6`）。
3. **设备状态与分工艺 UPH**：
   - 设备状态统一映射为 `运行中` / `空闲` / `故障中` / `锁定`；
   - `DB` 按 `单芯工艺`/`双芯工艺`、`WB` 按 `焊线1`~`焊线6` 下发 `supported` 与 `actual_shift_cap`（12h 实际产能，`TP` 外协为 24h 日产能）。
4. **WIP 防重复排产**：已在机台加工中的批次需同时出现在 `wip-lots`（带当前 `machine_id` 与 `progress_pct`）中，避免 APS 将已在制批次重复排入第一站。

### 第 3 步：单接口联调与字段验收（建议用 Postman / curl）
逐一验证 8 个接口返回 `status: 200` 且字段齐全，例如使用 `curl` 校验设备与订单接口：
```bash
curl -H "X-APS-Token: 约定密钥" "http://{MES主机}/api/mes/aps/machines"
curl -H "X-APS-Token: 约定密钥" "http://{MES主机}/api/mes/aps/orders"
```
如客户有独立 EAP / 数采网关，可额外配置其定时向 APS 的 `POST /api/v2/machines/uph/collect` 推送最新设备 UPH 与可用工艺状态。

### 第 4 步：在 APS 工作台切换数据源
1. 启动 APS 系统，打开左侧导航 **「模拟沙箱与 MES 接入」**；
2. 将 **数据源模式** 从 `本地模拟沙箱` 切换为 `客户 MES HTTP API`；
3. 填写客户 **MES 接口基地址（Base URL）** 与 **鉴权密钥（X-APS-Token）**；
4. 点击 **「保存适配器配置」**。

### 第 5 步：并行试运行与闭环回写上线
1. **并行核对（3~5 天）**：先只读拉取 MES 实盘数据在 APS 中排产，每日在 **「执行偏差看板」** 对比 APS 预测与车间实际报工，微调换型矩阵（分钟）与各机台 12h 实际产能参数，使预测准交率与实际偏差收敛至 ±10 分钟内。
2. **开启闭环回写**：核对无误后，MES 侧开放 **第 4 节** `POST /api/mes/aps/dispatch-plan` 接口，APS 调度员确认锁定排产方案后即可将派工序列下发至 MES 机台看板执行。
