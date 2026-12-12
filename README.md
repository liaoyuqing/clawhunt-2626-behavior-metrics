# 会所会员空间 · 健康分行为指标接口（S3-TRK-010）

FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL 16 实现的行为指标服务，为健康分的
「资源大厅行为」（权重 20%）分项提供原始值，并返回同会所的 P50 / P90 分位数。

- 单词接口：`GET /api/track/metrics/company/{company_id}?window=30|90`
- 批量接口：`POST /api/track/metrics/companies`（单次最多 200 家）
- 数据来源：日汇总表 `track_event_daily`（不扫原始事件表）
- 响应头 `X-Data-As-Of` 标注数据截至日期；该日期取该组织日汇总表的最新一天，
  不使用请求时钟，因此汇总滞后几天时也不会把「今天」当成数据日期。

## 1. 接口

### 1.1 单公司指标

```
GET /api/track/metrics/company/{company_id}?window=30
Authorization: Bearer <token>
```

`window` 只接受 `30` 或 `90`，缺省 30；其它值返回 `422`，`detail.code = TRACK_WINDOW_INVALID`。
公司不存在（或不在调用方组织内）返回 `404`，`detail.code = TRACK_COMPANY_NOT_FOUND`。
公司没有任何日汇总行时返回 200 与全零指标，而不是 404。

### 1.2 批量指标

```
POST /api/track/metrics/companies
Content-Type: application/json
Authorization: Bearer <token>

{"company_ids": ["<uuid>", "..."], "window": 30}
```

- 超过 200 个去重后的 id：`422`，`detail.code = TRACK_BATCH_TOO_LARGE`，且在访问数据库之前返回。
- 重复 id 会去重，`unique_results` 即去重后的返回数量；未命中的 id 放在 `missing_ids`。
- 空数组：`422`，`detail.code = TRACK_BATCH_EMPTY`。
- 响应体同时给出 `data_as_of`，与响应头一致。

### 1.3 返回字段

| 字段 | 含义 |
| --- | --- |
| `active_days` | 窗口内有任意行为的自然日数（去重） |
| `event_checkins` | 窗口内活动签到次数 |
| `resource_actions` | 资源大厅行为 = 浏览 + 发布 + 对接请求 |
| `faq_asks` | 窗口内 FAQ 咨询次数 |
| `last_active_at` | 窗口内最后一次行为时间（含微秒，UTC） |
| `resource_hall_raw` | 健康分「资源大厅行为」分项的原始值：`views` / `posts` / `connects` / `active_days` |
| `resource_hall_weight` | 该分项权重 `0.2` |
| `venue_percentiles` | 同会所（同 site）公司的 `resource_actions` 分位数：`resource_actions_p50` / `resource_actions_p90` / `sample_size` |
| `data_as_of` | 数据截至日期（日汇总表最新一天），无汇总数据时为 `null` |

批量响应外层还有 `requested_count` / `unique_results` / `count` / `missing_ids`。
分位数与主指标来自同一条 SQL、同一个数据快照，不会出现「指标是昨天的、分位数是前天的」。

## 2. 认证与权限

只允许内部服务与员工调用；会员 token 返回 `403`，无 token / token 过期返回 `401`。
授权检查在参数校验与数据库访问之前执行，因此会员用非法 `window` 调也会先得到 `403`。
`403` 响应体只含 `{"detail": "<字符串>"}`，不含任何指标数值。

Token 为 `v1.<base64url(payload)>.<hmac-sha256>`，payload 字段：

```
{"sub": "service-a", "subject_type": "internal_service|staff|member",
 "org_id": "<uuid>", "site_id": "<uuid>|null", "exp": <unix 秒>}
```

签名密钥来自环境变量 `TRACK_TOKEN_SECRET`，不写进代码或仓库。

## 3. 快速开始

要求：Python 3.11+、PostgreSQL 16。

```bash
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

准备一个 PostgreSQL 16（自带 compose 文件，`db` 为主机名）：

```bash
docker compose up -d db
export TRACK_DB_HOST=db          # 亦可直接给 TRACK_DATABASE_URL 完整 DSN
export TRACK_DB_PORT=5432
export TRACK_DB_NAME=track_metrics
export TRACK_DB_USER=track
export TRACK_DB_PASSWORD='<local only>'
export TRACK_TOKEN_SECRET='<local development secret>'
export TRACK_DB_SCHEMA=track_metrics
```

也可以把 `TRACK_DATABASE_URL` 指向任何可达的 PostgreSQL 16 实例，或改用上面这组 `TRACK_DB_*`
分量（两者都给时以 `TRACK_DATABASE_URL` 优先）。连接信息只从环境变量读取，仓库里不出现主机地址与口令。
注意 `TRACK_DB_SCHEMA` 是**同一数据库内的 schema 名**，用于测试与基准隔离。

建表：

```bash
alembic upgrade head
```

启动：

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

`GET /healthz` 返回 `{"status": "ok"}`。

## 4. 测试

```bash
export TRACK_DATABASE_URL="postgresql+psycopg://.../track_metrics"
export TRACK_TOKEN_SECRET="test-secret"
pytest -q
```

测试会用 `TRACK_DATABASE_URL` 指向的真实 PostgreSQL 16 建表并在每个用例前清空业务表，
不使用 SQLite。覆盖范围：

- AC1：接口数值与日汇总表聚合一致（含 30/90 天窗口、无数据公司、`last_active_at` 微秒）
- AC2：200 家批量 P95 < 300ms、语句数 ≤ 6（实测 1 条）
- AC3：会员 token `403`、匿名/过期 `401`、403 响应体不泄漏指标、先鉴权后校验
- AC4：`X-Data-As-Of` 等于日汇总表最新一天而非今天、批量响应头与体一致、空汇总为 null

## 5. 基准测试（AC2）

```bash
python bench/p95_200.py            # 30 次正式采样，10 次预热，写 docs/bench/p95-200.log
pytest -q -m bench                 # 同一基准的测试入口
```

基准用 200 家虚构企业与 30 天日汇总（6000 行）真实落库后压测，报告 nearest-rank P95、
最小/均值/最大值与每批次 SQL 语句数，原始输出见 `docs/bench/p95-200.log`。

性能要点：

- 整页只发 **1 条 SQL**：聚合、分位数（`percentile_cont`）、数据截至日期在同一条语句内完成，
  不会退化成每家一条查询（朴素的 200 家循环 = 200 条语句，测试里有对照）。
- 分位数用 `percentile_cont` 线性插值，与接口返回定义一致。
- 基准在灌数据并提交后执行 `ANALYZE`，模拟生产环境 autovacuum 之后的统计信息；
  刚 TRUNCATE 完就压测会因统计信息过期而让规划器选到慢计划（本机复现约 330ms vs 50ms）。

## 6. 目录结构

```
app/main.py                     FastAPI 入口
app/db.py                       引擎 / Session / schema 绑定
app/models.py                   companies、track_event_daily 映射
app/track/metrics_service.py    单条 SQL 的聚合与分位数
app/track/authz.py              token 解析与内部调用方校验
app/api/track/metrics.py        两个 HTTP 接口
alembic/versions/0001_*.py      建表迁移
bench/p95_200.py                200 家批量基准
tests/                          AC1-AC4 用例
docs/bench/p95-200.log          基准原始输出
```

## 7. 数据处理说明

- 仓库与测试只使用虚构企业名与随机 UUID，不含任何真实客户名称、真实个人信息或密钥。
- 连接串、签名密钥全部来自环境变量；`.env` 已被 `.gitignore` 排除。
- 日汇总表按 `(org_id, company_id, day)` 唯一，软删除行（`deleted_at`）不参与统计。
