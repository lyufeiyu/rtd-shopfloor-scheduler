cd E:\RTD_git\rtd-shopfloor-scheduler

python -X utf8 backend/inspect_mes_api.py --base-url "http://202.105.188.97:5090/small/html/newapi/aps" --prompt-token --output "new_mes-overview.json"

# REQ-19951 · APS「下一工站」排产 · MES 接口文档

| 项 | 内容 |
|----|------|
| 禅道 | 19951 |
| 提供方 | 华达微 MES |
| 消费方 | APS / 排产引擎 |
| 协议 | HTTP + JSON，`UTF-8` |
| 类型 | 只读查询（不写库） |
| 分支 | `dev-19951-20261019-aps-next-step-api` |
| 关联 | 方案见 `REQ-19951-APS下一工站排产对外接口-方案.md`；简版联调见 `REQ-19951-APS对接说明.md` |

---

## 1. 概述

MES 提供 **5 个**对外接口，对应 APS 工作表：

| # | 接口 action | APS 工作表 | 说明 |
|---|-------------|------------|------|
| 1 | `machine` | 3-设备表 | 设备名、UPH、状态 |
| 2 | `plan_machine` | 5-工艺路线-设备表 | 工艺路线 × 工站 × 设备 |
| 3 | `wip` | 6-WIP在制表 | 在制批次及当前工站/设备 |
| 4 | `priority` | 7-优先级 | 有在制批次的制造单优先级 |
| 5 | `lot_flow` | 8-制造单批次流转表 | 在制批次及下一工站 |

建议拉数顺序：`machine` → `plan_machine` → `priority` → `wip` / `lot_flow`（后两者可并行）。

---

## 2. 通用约定

### 2.1 地址

**本地 / 未配短链反向代理时请用长地址**（DocumentRoot 在项目根时）：

```
GET/POST http://{MES主机}/small/html/newapi/aps/{action}
```

正式环境地址：http://202.105.188.97:5090

短地址（仅当站点已把 `/newapi` 指到 `small/html` 或配了等价 rewrite 时可用）：

```
GET/POST http://{MES主机}/newapi/aps/{action}
```

`plan_machine`、`lot_flow` 支持下划线路径（与 camelCase 路由等价）。

### 2.2 鉴权

| 方式 | 写法 |
|------|------|
| Header（推荐） | `X-APS-Token: {密钥}` |
| Query | `?token={密钥}` |

密钥配置在 MES `small/application/config.ini`：

```ini
[aps_api]
token = 双方约定的密钥
max_rows = 10000
```

| 情况 | status | message |
|------|--------|---------|
| 未配置 token | 401 | APS 接口未配置 token… |
| token 错误/缺失 | 401 | 鉴权失败 |
| action 不存在 | 404 | 接口不存在 |
| 服务端异常 | 500 | 错误原因 |

不走 MES 登录 Session。

### 2.3 公共参数

GET Query 或 POST JSON Body 均可（Query 优先于缺省；Body 中非空字段也会被读取）。

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|------|------|------|
| page | int | 否 | 1 | 页码，从 1 起 |
| page_size | int | 否 | 500 | 每页条数；最大 **2000**；传 **0** 表示尽量一次全量（受 `max_rows` 限制，默认 10000） |
| lang | string | 否 | （空） | 传 `cn` 时 `result` 内键名为中文（对齐 APS 表头）；默认英文蛇形 |

各接口另有筛选参数，见第 3 节。空值字段返回 `""` 或数值 `0`，**不填** `-`。

### 2.4 统一响应

```json
{
  "status": 200,
  "message": "ok",
  "total": 100,
  "page": 1,
  "page_size": 500,
  "result": []
}
```

| 字段 | 说明 |
|------|------|
| status | 业务状态码：200 成功；401/404/500 见上 |
| message | 说明文案 |
| total | 符合条件总条数（分页前） |
| page | 当前页 |
| page_size | 本次请求的 page_size（全量时可能为 0） |
| result | 数据数组 |

Content-Type：`application/json; charset=utf-8`。

### 2.5 ApiPost / Postman

1. Method：`GET`（或 `POST`）  
2. URL：`http://{MES}/newapi/aps/wip`  
3. Headers：`X-APS-Token` = 约定密钥  
4. Params：`page=1`、`page_size=20`；需要中文键加 `lang=cn`

---

## 3. 接口明细

### 3.1 设备表 · `machine`

**URL**

```
GET/POST /newapi/aps/machine
```

**筛选参数**

| 参数 | 说明 |
|------|------|
| machine_name | 设备名模糊匹配（`LIKE %值%`） |
| step_name | 工站精确匹配（用于收窄参与聚合的设备行） |

**数据规则**

- 来源：`machinelist`，按 `machine_num`（设备名）去重一行。  
- UPH：同号多行取 **max**。  
- 状态优先级：停机（`is_stop=1`）> 锁定（`is_hold=1` 或 `status=0`）> 可用。

**result 字段**

| 英文键 | 中文键（lang=cn） | 类型 | 说明 |
|--------|-------------------|------|------|
| machine_name | 设备名 | string | 设备编码 |
| uph | 设备产能UPH | number | 空按 0 |
| machine_status | 设备状态 | string | `可用` / `停机` / `锁定` |

**请求示例**

```http
GET /newapi/aps/machine?page=1&page_size=100 HTTP/1.1
Host: {MES}
X-APS-Token: {token}
```

**响应示例**

```json
{
  "status": 200,
  "message": "ok",
  "total": 2,
  "page": 1,
  "page_size": 100,
  "result": [
    {
      "machine_name": "DB017",
      "uph": 1200,
      "machine_status": "可用"
    },
    {
      "machine_name": "WB003",
      "uph": 800,
      "machine_status": "停机"
    }
  ]
}
```

---

### 3.2 工艺路线-设备表 · `plan_machine`

**URL**

```
GET/POST /newapi/aps/plan_machine
```

**筛选参数**

| 参数 | 说明 |
|------|------|
| process_plan | 工艺路线精确匹配 |
| step_name | 工站精确匹配 |
| machine_name | 设备名模糊匹配 |

**数据规则**

- `machinelist` 联 `step`（`step.name = machinelist.step_name`）。  
- 按「工艺路线 + 工站 + 设备」去重分行。

**result 字段**

| 英文键 | 中文键（lang=cn） | 类型 | 说明 |
|--------|-------------------|------|------|
| process_plan | 工艺路线 | string | |
| step_name | 工站 | string | |
| machine_name | 设备 | string | |

**响应示例**

```json
{
  "status": 200,
  "message": "ok",
  "total": 1,
  "page": 1,
  "page_size": 500,
  "result": [
    {
      "process_plan": "TO-220CM",
      "step_name": "DB1",
      "machine_name": "DB017"
    }
  ]
}
```

---

### 3.3 WIP 在制表 · `wip`

**URL**

```
GET/POST /newapi/aps/wip
```

**筛选参数**

| 参数 | 说明 |
|------|------|
| order_code | 制造单号模糊匹配 |
| lot_num | 批次模糊匹配 |
| step_name | 工站精确匹配 |
| process_plan | 工艺路线精确匹配 |

**数据规则**

- 来源：`lot_info`。  
- 默认范围：`status IN ('active','linestore')` 且 `qty_current > 0`。  
- 投产时间：优先 `check_in_time`，否则 `start_time`；无效零日期返回空串。  
- 设备：`check_in_mc`（未上机为空串）。

**result 字段**

| 英文键 | 中文键（lang=cn） | 类型 | 说明 |
|--------|-------------------|------|------|
| order_code | 制造单号 | string | |
| lot_num | 批次 | string | |
| machine_name | 设备 | string | 当前上机设备，可空 |
| step_name | 工站 | string | 当前工站 |
| process_plan | 工艺路线 | string | |
| start_time | 投产时间 | string | `Y-m-d H:i:s` 或 `""` |
| qty | 数量 | number | 当前数量 |

**请求示例**

```http
GET /newapi/aps/wip?page=1&page_size=20&step_name=DB1 HTTP/1.1
Host: {MES}
X-APS-Token: {token}
```

**响应示例**

```json
{
  "status": 200,
  "message": "ok",
  "total": 1,
  "page": 1,
  "page_size": 20,
  "result": [
    {
      "order_code": "CM2610H17",
      "lot_num": "CM2610H17-004",
      "machine_name": "DB017",
      "step_name": "DB1",
      "process_plan": "TO-220CM",
      "start_time": "2026-10-18 01:00:13",
      "qty": 3200
    }
  ]
}
```

**中文键示例**（`lang=cn`）

```json
{
  "制造单号": "CM2610H17",
  "批次": "CM2610H17-004",
  "设备": "DB017",
  "工站": "DB1",
  "工艺路线": "TO-220CM",
  "投产时间": "2026-10-18 01:00:13",
  "数量": 3200
}
```

---

### 3.4 优先级 · `priority`

**URL**

```
GET/POST /newapi/aps/priority
```

**筛选参数**

| 参数 | 说明 |
|------|------|
| order_code | 制造单号模糊匹配 |

**数据规则**

- 制造单集合：存在在制 WIP（与 `wip` 同口径）的 `order_code` 去重。  
- 优先级：`wafer_store.urgent_grade`；空按 **0**。

**result 字段**

| 英文键 | 中文键（lang=cn） | 类型 | 说明 |
|--------|-------------------|------|------|
| order_code | 制造单号 | string | |
| priority | 优先级 | number | 整数；紧急常用 1 |

**响应示例**

```json
{
  "status": 200,
  "message": "ok",
  "total": 1,
  "page": 1,
  "page_size": 500,
  "result": [
    {
      "order_code": "CM2610H17",
      "priority": 1
    }
  ]
}
```

---

### 3.5 制造单批次流转表 · `lot_flow`

**URL**

```
GET/POST /newapi/aps/lot_flow
```

**筛选参数**（同 `wip`）

| 参数 | 说明 |
|------|------|
| order_code | 制造单号模糊 |
| lot_num | 批次模糊 |
| step_name | 工站精确 |
| process_plan | 工艺路线精确 |

**数据规则**

- 批次范围同 `wip`（在制）。  
- `next_step`：按工艺路线顺序计算下一工站（对齐 `LabStep::get_next_step` 口径）；末站为空串 `""`。

**result 字段**

| 英文键 | 中文键（lang=cn） | 类型 | 说明 |
|--------|-------------------|------|------|
| order_code | 制造单号 | string | |
| lot_num | 批次 | string | |
| qty | 数量 | number | |
| process_plan | 工艺路线 | string | |
| next_step | 下一工站 | string | 末站为 `""` |

**响应示例**

```json
{
  "status": 200,
  "message": "ok",
  "total": 1,
  "page": 1,
  "page_size": 500,
  "result": [
    {
      "order_code": "CM2610H17",
      "lot_num": "CM2610H17-004",
      "qty": 3200,
      "process_plan": "TO-220CM",
      "next_step": "WB1"
    }
  ]
}
```

---

## 4. curl 速查

```bash
BASE="http://{MES}"
TOKEN="双方约定的密钥"

curl -s "$BASE/newapi/aps/machine?page=1&page_size=500" -H "X-APS-Token: $TOKEN"
curl -s "$BASE/newapi/aps/plan_machine?page=1&page_size=500" -H "X-APS-Token: $TOKEN"
curl -s "$BASE/newapi/aps/wip?page=1&page_size=500" -H "X-APS-Token: $TOKEN"
curl -s "$BASE/newapi/aps/priority?page=1&page_size=500" -H "X-APS-Token: $TOKEN"
curl -s "$BASE/newapi/aps/lot_flow?page=1&page_size=500" -H "X-APS-Token: $TOKEN"

# 中文键
curl -s "$BASE/newapi/aps/wip?lang=cn&page_size=20" -H "X-APS-Token: $TOKEN"

# 全量（受 max_rows 限制）
curl -s "$BASE/newapi/aps/machine?page_size=0" -H "X-APS-Token: $TOKEN"
```

---

## 5. 配置与部署说明

| 项 | 说明 |
|----|------|
| 配置文件 | `small/application/config.ini` → `[aps_api]` |
| 离线包 | **不含** `config.ini`，生产环境需手工配置 token |
| 超时建议 | APS 侧 HTTP 超时 ≥ 30s |
| 本期不做 | APS 回写排产结果到 MES |

---

## 6. 状态码汇总

| status | 含义 |
|--------|------|
| 200 | 成功 |
| 401 | 未配置 token / 鉴权失败 |
| 404 | 接口不存在 |
| 500 | 服务端异常（message 为原因） |

---

*文档版本：与实现同步（2026-10-20）。*
