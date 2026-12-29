# 表格错别字校验服务 API 接口文档

- **服务名称**：表格错别字校验服务 (`table_words`)
- **当前版本**：`0.1.0`
- **默认地址**：`http://127.0.0.1:5029`（可在 `config.yaml` 的 `server.host` / `server.port` 中修改）
- **OpenAPI 规范文件**：[openapi.json](./openapi.json)（OpenAPI `3.1.0`）
- **在线交互文档**：服务启动后访问 `http://127.0.0.1:5029/docs`（Swagger UI）或 `http://127.0.0.1:5029/redoc`
- **数据格式**：统一使用 `application/json; charset=utf-8`

---

## 一、接口总览

| 方法 | 路径 | 功能说明 | 成功状态码 |
| --- | --- | --- | --- |
| `POST` | `/api/v1/check` | 提交表格错别字校验（支持 `sync` 同步与 `async` 异步） | `200`（sync）/ `202`（async） |
| `GET` | `/api/v1/tasks/{task_id}` | 查询任务状态、实时进度、回调状态及可选行结果 | `200` |
| `GET` | `/api/v1/tasks/{task_id}/results` | 分页 / 筛选查询任务行级校验结果 | `200` |
| `GET` | `/api/v1/tasks` | 分页查询历史校验任务列表 | `200` |
| `POST` | `/api/v1/tasks/{task_id}/callback/retry` | 手动重新推送一次异步任务回调 | `200` |
| `GET` | `/health` | 健康检查（含 MySQL 连通性与模型配置摘要） | `200`（正常）/ `503`（异常） |

---

## 二、通用错误响应

| HTTP 状态码 | 场景 | 响应格式示例 |
| --- | --- | --- |
| `400` | 业务参数校验失败（如单次行数超过 `max_rows_per_request`、重推未配置 `callback_url` 的任务） | `{"detail": "单次请求行数 (1200) 超过上限 (1000)"}` |
| `404` | 指定的 `task_id` 不存在 | `{"detail": "任务不存在: xxx"}` |
| `409` | 任务当前状态不支持该操作（如对 `pending` / `running` 中的任务手动重推回调） | `{"detail": "任务尚未完成，暂不支持重新推送回调"}` |
| `422` | 请求体或 Query 参数不符合 Schema 校验规则（如 `rows` 为空、`callback_url` 非 `http(s)://`） | `{"detail": [{"loc": [...], "msg": "...", "type": "..."}]}` |
| `503` | `/health` 检查发现数据库不可达 | `{"status": "degraded", "database": "disconnected", ...}` |

---

## 三、接口详情

### 1. 提交表格错别字校验

- **路径**：`POST /api/v1/check`
- **说明**：传入 JSON 对象数组（每个元素代表表格一行，表头为 key，单元格内容为 value）。
  - `mode="sync"`（默认）：等待全部行并发校验完成后直接返回 `HTTP 200` 及完整结果。
  - `mode="async"`：创建任务后立即返回 `HTTP 202` 与 `task_id`，后台并发执行，可配合 `callback_url` 回调或轮询进度。

#### 请求体字段（`CheckRequest`）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `rows` | `array<object>` | 是 | - | 表格行列表，至少包含 `1` 行，上限由 `config.yaml` 中 `check.max_rows_per_request` 控制（默认 `1000`） |
| `mode` | `"sync" \| "async"` | 否 | `"sync"` | 执行模式 |
| `callback_url` | `string \| null` | 否 | `null` | 异步任务完成后的 Webhook 回调地址，非空时必须以 `http://` 或 `https://` 开头（仅 `async` 模式生效） |
| `callback_headers` | `object \| null` | 否 | `null` | 回调请求附加的自定义 HTTP Header（`key: value` 均为字符串，仅 `async` 模式生效） |
| `callback_meta` | `object \| null` | 否 | `null` | 回调时原样透传的业务上下文数据，服务不解析其内部结构（仅 `async` 模式生效） |
| `options` | `CheckOptions \| null` | 否 | `null` | 本次请求的自定义校验偏好（会与 `config.yaml` 的全局默认配置合并生效） |

#### `options` 子字段（`CheckOptions`）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `strictness` | `"loose" \| "normal" \| "strict" \| null` | 否 | 沿用全局（默认 `"normal"`） | 校验严格度档位 |
| `ignore_fields` | `array<string>` | 否 | `[]` | 跳过不校验的列名列表（与全局配置去重合并） |
| `whitelist_terms` | `array<string>` | 否 | `[]` | 专有名词 / 术语白名单，防止误报（与全局配置去重合并） |
| `custom_rules` | `array<string>` | 否 | `[]` | 自然语言补充校验规则（与全局配置去重合并后追加至提示词） |

> 说明：发往大模型前会自动剔除 `ignore_fields`、`null`、布尔值、纯数字以及不包含中英文字符的空文本/纯符号字段；若某行过滤后没有待检文本，直接判定 `is_valid=true` 并跳过模型调用。

#### 同步模式请求示例

```json
{
  "rows": [
    {
      "编号": "XM-001",
      "项目名称": "智慧城市建社方案",
      "负责人": "张三",
      "备注": "按期完诚交付"
    },
    {
      "编号": "XM-002",
      "项目名称": "数据治理平台",
      "负责人": "李四",
      "备注": "正常推进"
    }
  ],
  "mode": "sync",
  "options": {
    "strictness": "normal",
    "ignore_fields": ["编号"],
    "whitelist_terms": ["智算中心", "数仓"],
    "custom_rules": ["忽略中英文标点差异"]
  }
}
```

#### 同步模式响应示例（`HTTP 200`，`SyncCheckResponse`）

```json
{
  "task_id": "a7f2c1e0-8b3d-4e9a-9c12-1234567890ab",
  "mode": "sync",
  "status": "completed",
  "summary": {
    "total_rows": 2,
    "completed_rows": 2,
    "valid_rows": 1,
    "invalid_rows": 1,
    "failed_rows": 0,
    "progress": 100.0
  },
  "results": [
    {
      "row_index": 0,
      "status": "success",
      "is_valid": false,
      "errors": [
        {
          "field": "项目名称",
          "original": "建社",
          "suggestion": "建设",
          "reason": "“建社”应为“建设”，属同音别字"
        },
        {
          "field": "备注",
          "original": "完诚",
          "suggestion": "完成",
          "reason": "“完诚”应为“完成”，属同音别字"
        }
      ],
      "error_message": null,
      "latency_ms": 2689,
      "row_data": null
    },
    {
      "row_index": 1,
      "status": "success",
      "is_valid": true,
      "errors": [],
      "error_message": null,
      "latency_ms": 1420,
      "row_data": null
    }
  ],
  "created_at": "2026-12-29T03:00:00.123000",
  "finished_at": "2026-12-29T03:00:02.850000"
}
```

#### 单行调用失败时的响应片段（`partial_failed` 场景）

当某行模型调用在重试耗尽后仍失败时，不会阻塞其他行，整体任务状态标记为 `partial_failed`（若全部行失败则为 `failed`）：

```json
{
  "row_index": 6,
  "status": "failed",
  "is_valid": null,
  "errors": [],
  "error_message": "APITimeoutError: Request timed out.",
  "latency_ms": null,
  "row_data": null
}
```

#### 异步模式请求示例

```json
{
  "rows": [
    {"项目名称": "智慧城市建社方案", "备注": "按期完诚交付"},
    {"项目名称": "数据治理平台", "备注": "正常推进"}
  ],
  "mode": "async",
  "callback_url": "https://example.com/webhook/table-check",
  "callback_headers": {
    "Authorization": "Bearer your-token"
  },
  "callback_meta": {
    "business_id": "sheet_20261229_01",
    "operator": "wangwu"
  },
  "options": {
    "strictness": "normal",
    "ignore_fields": ["编号"]
  }
}
```

#### 异步模式响应示例（`HTTP 202`，`AsyncCheckResponse`）

```json
{
  "task_id": "a7f2c1e0-8b3d-4e9a-9c12-1234567890ab",
  "mode": "async",
  "status": "pending",
  "total_rows": 2,
  "status_url": "/api/v1/tasks/a7f2c1e0-8b3d-4e9a-9c12-1234567890ab",
  "results_url": "/api/v1/tasks/a7f2c1e0-8b3d-4e9a-9c12-1234567890ab/results",
  "created_at": "2026-12-29T03:00:00.123000"
}
```

#### PowerShell 调用示例

```powershell
$body = @{
  rows = @(
    @{ "项目名称" = "智慧城市建社方案"; "备注" = "按期完诚交付" },
    @{ "项目名称" = "数据治理平台"; "备注" = "正常推进" }
  )
  mode = "sync"
} | ConvertTo-Json -Depth 5

Invoke-RestMethod -Uri "http://127.0.0.1:5029/api/v1/check" `
  -Method Post `
  -ContentType "application/json; charset=utf-8" `
  -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
```

#### curl 调用示例

```bash
curl -X POST "http://127.0.0.1:5029/api/v1/check" \
  -H "Content-Type: application/json" \
  -d '{"rows":[{"项目名称":"智慧城市建社方案","备注":"按期完诚交付"}],"mode":"sync"}'
```

---

### 2. 查询任务状态与实时进度

- **路径**：`GET /api/v1/tasks/{task_id}`
- **说明**：轮询异步任务进度与最终状态，默认不返回行明细以保持响应轻量；如需一次性拉取全部行结果，可传入 `include_results=true`。

#### 路径与 Query 参数

| 位置 | 参数名 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| Path | `task_id` | `string` | 是 | - | 任务 UUID |
| Query | `include_results` | `boolean` | 否 | `false` | 是否一并返回全部行校验结果 `results` |

#### 响应示例（`HTTP 200`，`TaskStatusResponse`）

```json
{
  "task_id": "a7f2c1e0-8b3d-4e9a-9c12-1234567890ab",
  "mode": "async",
  "status": "completed",
  "summary": {
    "total_rows": 120,
    "completed_rows": 120,
    "valid_rows": 115,
    "invalid_rows": 5,
    "failed_rows": 0,
    "progress": 100.0
  },
  "callback": {
    "url": "https://example.com/webhook/table-check",
    "status": "success",
    "attempts": 1,
    "last_error": null
  },
  "results": null,
  "created_at": "2026-12-29T03:00:00.123000",
  "started_at": "2026-12-29T03:00:00.145000",
  "finished_at": "2026-12-29T03:00:28.910000",
  "updated_at": "2026-12-29T03:00:29.200000"
}
```

---

### 3. 分页 / 筛选查询任务行级结果

- **路径**：`GET /api/v1/tasks/{task_id}/results`
- **说明**：适用于大表格任务，支持只筛选异常行（有错别字或调用失败）、按行状态筛选及附带原始行数据。

#### 路径与 Query 参数

| 位置 | 参数名 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| Path | `task_id` | `string` | 是 | - | 任务 UUID |
| Query | `only_invalid` | `boolean` | 否 | `false` | `true` 时仅返回 `is_valid=false` 或 `status=failed` 的行 |
| Query | `status` | `string \| null` | 否 | `null` | 按行状态过滤：`pending` / `running` / `success` / `failed` |
| Query | `include_raw` | `boolean` | 否 | `false` | 是否在每条结果中附带原始 `row_data` |
| Query | `page` | `integer` | 否 | `1` | 页码（≥ 1） |
| Query | `page_size` | `integer` | 否 | `50` | 每页条数（1 ~ 500） |

#### 响应示例（`HTTP 200`，`TaskResultsPageResponse`）

```json
{
  "task_id": "a7f2c1e0-8b3d-4e9a-9c12-1234567890ab",
  "status": "completed",
  "page": 1,
  "page_size": 50,
  "total": 1,
  "items": [
    {
      "row_index": 0,
      "status": "success",
      "is_valid": false,
      "errors": [
        {
          "field": "项目名称",
          "original": "建社",
          "suggestion": "建设",
          "reason": "“建社”应为“建设”，属同音别字"
        }
      ],
      "error_message": null,
      "latency_ms": 1820,
      "row_data": {
        "项目名称": "智慧城市建社方案",
        "负责人": "张三"
      }
    }
  ]
}
```

---

### 4. 分页查询历史任务列表

- **路径**：`GET /api/v1/tasks`
- **说明**：按 `created_at` 倒序返回历史校验任务摘要列表。

#### Query 参数

| 参数名 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `status` | `string \| null` | 否 | `null` | 按任务状态筛选（见文末状态枚举） |
| `mode` | `"sync" \| "async" \| null` | 否 | `null` | 按执行模式筛选 |
| `page` | `integer` | 否 | `1` | 页码（≥ 1） |
| `page_size` | `integer` | 否 | `20` | 每页条数（1 ~ 200） |

#### 响应示例（`HTTP 200`，`TaskListResponse`）

```json
{
  "page": 1,
  "page_size": 20,
  "total": 1,
  "items": [
    {
      "task_id": "a7f2c1e0-8b3d-4e9a-9c12-1234567890ab",
      "mode": "async",
      "status": "completed",
      "summary": {
        "total_rows": 2,
        "completed_rows": 2,
        "valid_rows": 1,
        "invalid_rows": 1,
        "failed_rows": 0,
        "progress": 100.0
      },
      "callback_status": "success",
      "created_at": "2026-12-29T03:00:00.123000",
      "finished_at": "2026-12-29T03:00:02.850000"
    }
  ]
}
```

---

### 5. 手动重新推送异步任务回调

- **路径**：`POST /api/v1/tasks/{task_id}/callback/retry`
- **说明**：当回调接收端临时故障且自动重试耗尽后，可调用此接口使用任务原 `callback_url`、`callback_headers`、`callback_meta` 重新推送一次（仍沿用配置的回调重试策略）。
- **限制**：任务必须存在（否则 `404`）、已配置 `callback_url`（否则 `400`），且不能处于 `pending` / `running` 状态（否则 `409`）。

#### 响应示例（`HTTP 200`，`CallbackInfo`）

```json
{
  "url": "https://example.com/webhook/table-check",
  "status": "success",
  "attempts": 1,
  "last_error": null
}
```

---

### 6. 健康检查

- **路径**：`GET /health`
- **说明**：检测数据库连通性，并返回当前加载的大模型配置摘要。

#### 响应示例（`HTTP 200` 正常 / `HTTP 503` 异常）

```json
{
  "status": "ok",
  "database": "connected",
  "database_error": null,
  "model": "qwen3.5-122b-a10b",
  "reasoning_effort": "none",
  "batch_size": 10
}
```

---

## 四、Webhook 异步回调协议

当 `mode="async"` 且请求中传入了 `callback_url` 时，任务全部行处理结束后，服务会向 `callback_url` 发起 `POST` 请求。

### 回调请求头（Headers）

- 默认附加：`Content-Type: application/json`
- 自动附加：`X-Task-Id: <task_id>`（建议接收方用此 Header 做幂等去重）
- 合并提交任务时传入的 `callback_headers`（如有）

### 回调请求体（JSON）

```json
{
  "task_id": "a7f2c1e0-8b3d-4e9a-9c12-1234567890ab",
  "mode": "async",
  "status": "completed",
  "summary": {
    "total_rows": 2,
    "completed_rows": 2,
    "valid_rows": 1,
    "invalid_rows": 1,
    "failed_rows": 0,
    "progress": 100.0
  },
  "results": [
    {
      "row_index": 0,
      "status": "success",
      "is_valid": false,
      "errors": [
        {
          "field": "项目名称",
          "original": "建社",
          "suggestion": "建设",
          "reason": "“建社”应为“建设”，属同音别字"
        }
      ],
      "error_message": null,
      "latency_ms": 2100,
      "row_data": null
    },
    {
      "row_index": 1,
      "status": "success",
      "is_valid": true,
      "errors": [],
      "error_message": null,
      "latency_ms": 1300,
      "row_data": null
    }
  ],
  "callback_meta": {
    "business_id": "sheet_20261229_01",
    "operator": "wangwu"
  },
  "created_at": "2026-12-29T03:00:00.123000",
  "finished_at": "2026-12-29T03:00:02.850000"
}
```

### 回调成功判定与重试机制

- 接收方返回任意 `2xx` HTTP 状态码即判定回调成功（`callback.status = "success"`）。
- 超时（默认 `15s`）或非 `2xx` 时，按 `config.yaml` 中 `callback.max_retries`（默认 `3`）与 `callback.retry_delays`（默认 `[2, 6, 18]` 秒）自动退避重试（总计最多发送 `1 + 3 = 4` 次）。
- 每次尝试结果都会实时更新至 `check_tasks` 表的 `callback_status`、`callback_attempts`、`callback_last_error`。

---

## 五、状态与枚举说明

### 任务状态（`TaskStatus`）

| 值 | 说明 |
| --- | --- |
| `pending` | 已创建待执行 |
| `running` | 执行中 |
| `completed` | 全部行校验成功（可能含 `is_valid=false` 的错别字行） |
| `partial_failed` | 部分行调用 LLM 失败，其余行已完成 |
| `failed` | 全部行调用 LLM 失败 |
| `interrupted` | 服务重启前未完成，启动恢复时自动标记为中断 |

### 行状态（`RowStatus`）

| 值 | 说明 |
| --- | --- |
| `pending` | 待处理 |
| `running` | 处理中 |
| `success` | 模型校验完成（结果见 `is_valid` 与 `errors`） |
| `failed` | 模型调用重试后仍失败（`is_valid` 为 `null`，原因见 `error_message`） |

### 回调状态（`CallbackStatus`）

| 值 | 说明 |
| --- | --- |
| `none` | 无需回调（`sync` 模式或未传 `callback_url`） |
| `pending` | 等待回调或重试中 |
| `success` | 回调已成功（收到 `2xx`） |
| `failed` | 重试耗尽后仍失败 |

### 校验严格度（`StrictnessLevel`）

| 值 | 说明 |
| --- | --- |
| `loose` | 宽松：仅报告极其明显、毫无疑义的错别字或漏/多字 |
| `normal` | 标准（默认）：检出同音字、形近字、常见错别字及明显漏/多字 |
| `strict` | 严格：除错别字外，也检出疑似错字、明显搭配不当或用词不规范 |
