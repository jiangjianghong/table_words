# 表格错别字校验服务 (table_words)

基于 **FastAPI + MySQL + OpenAI 兼容大模型** 的表格 JSON 行级错别字校验服务。

将表格每一行作为一条 JSON 对象（列名为 key，单元格内容为 value）传入，服务通过并发控制逐行调用大模型完成错别字校验，支持 **同步（sync） / 异步（async）** 两种模式、**自定义校验偏好**、**实时进度查询**、**Webhook 异步回调（含重试与 `callback_meta` 透传）** 以及 **MySQL 持久化留痕**。

## 目录结构

```text
table_words/
├── app.py                     # 启动入口（读取 config.yaml 并启动 Uvicorn）
├── config.example.yaml        # 配置文件模板
├── pyproject.toml             # Python 3.12 依赖定义
├── src/
│   ├── config.py              # YAML 配置加载与 Pydantic 校验
│   ├── main.py                # FastAPI 应用工厂与生命周期管理
│   ├── schemas/check.py       # 请求/响应/进度/回调数据模型
│   ├── db/                    # SQLAlchemy 异步引擎、ORM 表模型与仓储层
│   ├── services/              # Prompt 构建、LLM 并发客户端、回调器、任务编排
│   └── api/                   # REST 接口路由
└── tests/                     # 单元与集成测试
```

## 快速开始

### 1. 准备配置文件

复制模板并填写真实 LLM 与 MySQL 配置（`config.yaml` 已被 `.gitignore` 忽略，不会提交到仓库）：

```powershell
Copy-Item config.example.yaml config.yaml
```

核心配置说明：

- `llm.reasoning_effort`：OpenAI 标准思考参数，支持 `"none"`（默认）或 `"low"`。
- `llm.batch_size`：并发调用大模型的信号量上限。
- `llm.max_retries` / `llm.retry_base_delay`：单行模型调用失败重试次数与基础退避秒数。
- `check`：全局默认严格度（`loose` / `normal` / `strict`）、忽略字段、白名单术语、自定义规则及单次请求最大行数。
- `callback`：异步回调超时、最大重试次数及退避间隔。

### 2. 安装依赖并启动

```powershell
uv sync --dev
uv run python app.py
```

服务启动时会自动：
1. 创建目标数据库（MySQL 模式下不存在时自动 `CREATE DATABASE`）与数据表（`check_tasks`、`check_task_rows`）。
2. 将重启前遗留的 `pending` / `running` 任务标记为 `interrupted`。

默认监听地址：`http://0.0.0.0:5029`，Swagger 文档：`http://127.0.0.1:5029/docs`。

## 主要接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/v1/check` | 提交校验任务；`mode="sync"`（默认）返回 `200` 完整结果，`mode="async"` 返回 `202` 与 `task_id` |
| `GET` | `/api/v1/tasks/{task_id}` | 查询任务状态、实时进度（`progress`）及回调状态；`include_results=true` 可一并返回全量行结果 |
| `GET` | `/api/v1/tasks/{task_id}/results` | 分页/筛选行级结果（`only_invalid`、`status`、`include_raw`、`page`、`page_size`） |
| `GET` | `/api/v1/tasks` | 分页查询历史任务列表（支持 `status`、`mode` 过滤） |
| `POST` | `/api/v1/tasks/{task_id}/callback/retry` | 手动重新推送异步任务回调 |
| `GET` | `/health` | 健康检查与数据库连接状态 |

### 请求示例

```json
{
  "rows": [
    {"项目名称": "智慧城市建社方案", "负责人": "张三", "编号": "XM-001", "备注": "按期完诚交付"},
    {"项目名称": "数据治理平台", "负责人": "李四", "编号": "XM-002", "备注": "正常推进"}
  ],
  "mode": "async",
  "callback_url": "https://example.com/webhook/table-check",
  "callback_headers": {
    "Authorization": "Bearer xxx"
  },
  "callback_meta": {
    "business_id": "sheet_20261228_01",
    "operator": "wangwu"
  },
  "options": {
    "strictness": "normal",
    "ignore_fields": ["编号"],
    "whitelist_terms": ["智算中心", "数仓"],
    "custom_rules": ["忽略中英文标点差异"]
  }
}
```

## 运行测试

```powershell
uv run pytest -v
```

## Docker 容器部署

根目录已提供全国内镜像源的 [Dockerfile](./Dockerfile)、[.dockerignore](./.dockerignore) 与 [docker-compose.yml](./docker-compose.yml)。默认镜像源：

- 基础镜像：`docker.m.daocloud.io/library/python:3.12-slim`
- APT 源：`mirrors.tuna.tsinghua.edu.cn`
- PyPI / uv 源：`https://pypi.tuna.tsinghua.edu.cn/simple`

### 1. 构建镜像

```powershell
docker build -t table-words:latest .
```

如需切换其他国内镜像源，可通过 `--build-arg` 覆盖：

```powershell
docker build -t table-words:latest `
  --build-arg PYTHON_IMAGE=docker.1ms.run/library/python:3.12-slim `
  --build-arg APT_MIRROR=mirrors.aliyun.com `
  --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple .
```

### 2. 使用 docker compose 启动

请先确保根目录存在已填好配置的 `config.yaml`（若容器需要连接**宿主机本机 MySQL**，可将 `config.yaml` 中的 `database.host` 设为 `host.docker.internal`）：

```powershell
docker compose up -d --build
```

### 3. 使用 docker run 启动

```powershell
docker run -d --name table-words `
  -p 5029:5029 `
  --add-host=host.docker.internal:host-gateway `
  -v "${PWD}\config.yaml:/app/config.yaml:ro" `
  table-words:latest
```
