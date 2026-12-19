# 押金台账：收取、抵扣与退还记录

会员空间平台 · 回款与开票对接（【S4-FIN-018】）。押金在租约期内是履约担保而非收入：
不开票、不进回款率；被抵扣时在应收侧产生需财务确认的核销记录；退还走两级审批，
实际退款在系统外通过银行转账完成，系统只记录执行日期、执行人与凭证附件。

金额一律以「分」存整数。业务表统一含 `id(UUID)、org_id、site_id、created_at、created_by、updated_at、deleted_at`（软删除）。
测试数据全部虚构。

## 表

| 表 | 职责 |
| --- | --- |
| `deposits` | 押金台账：合同、企业、应收、已收、余额（`balance_cents`）、状态 |
| `writeoffs` | 抵扣核销记录：`method=deposit_offset`，需财务确认 |
| `release_requests` | 退还申请：金额（分）、收款户名须与原付款户名一致 |
| `fee_items` | 分期/应收项：`fee_type` 取 `deposit` / `rent` / `service_fee` |
| `release_approvals` | 两级审批：`finance` 与 `site_manager` 各一行 |
| `event_dedup` | 事件幂等：`event_id + handler` 唯一 |

`deposits` 带 `CHECK (balance_cents >= 0)`，约束名 `ck_deposits_balance_cents_non_negative`，
模型（`app/models/deposit.py`）与迁移（`migrations/versions/0001_deposit_ledger.py`）都声明了它。

## 目录

```
app/
  config.py                     配置，只读环境变量
  clock.py                      时间来源（测试用 monkeypatch 冻结）
  db.py                         引擎与会话（按需创建）
  errors.py                     领域异常（服务层只抛这些）
  main.py                       FastAPI 应用与异常→状态码映射
  models/base.py                统一字段 mixin
  models/deposit.py             deposits / writeoffs / release_requests / release_approvals / event_dedup
  models/fee_item.py            fee_items
  services/deposit_ledger.py    建账、抵扣、确认、退还申请、审批、执行、发起退租
  services/invoicing.py         开票可选分期、回款率（统一口径只此一处）
  api/deposits.py               押金台账 REST 端点
  api/finance.py                只读路由 invoice-items / collection-rate
  consumers/deposit_received.py           事件入口一：押金到账
  consumers/deposit_release_requested.py  事件入口二：退还申请
  stubs/iam_stub.py             S2-IAM 接口桩
  stubs/finance.py              S4-FIN-001 分期接口桩（读写 fee_items）
migrations/versions/0001_deposit_ledger.py  Alembic 迁移（按 PostgreSQL 16 编写）
tests/                          5 个 pytest 文件
test.log                        本仓库最近一次 pytest 的真实输出
```

## 运行

依赖见 `requirements.txt`。配置与密钥只从环境变量读取：

| 变量 | 说明 |
| --- | --- |
| `DATABASE_URL` | SQLAlchemy 连接串，如 `postgresql+psycopg://user:pass@host:5432/db` |
| `REDIS_URL` | 事件消费者连接串 |
| `IAM_BASE_URL` / `IAM_TOKEN` | S2-IAM 接入地址与凭据（桩模式下可不设） |
| `DEPOSIT_STREAM` / `DEPOSIT_GROUP` / `DEPOSIT_CONSUMER` | 消费者流名、组名、消费者名（可选） |
| `DEPOSIT_TEST_DATABASE_URL` | 仅测试用：设置后夹具在该库上跑迁移并用它跑用例（不设则用 SQLite 内存库） |

```bash
export DATABASE_URL='postgresql+psycopg://user:pass@localhost:5432/deposit'
alembic upgrade head
uvicorn app.main:app
```

## 测试

```bash
python -m pytest -v
```

默认使用 SQLite 内存库 + `create_all`（见 `tests/conftest.py`），不依赖 PostgreSQL 与 Redis；
设置 `DEPOSIT_TEST_DATABASE_URL`（PostgreSQL 连接串）后，夹具改为在该库上执行 `alembic upgrade head`、
核对 `alembic_version` 已到 head（不再调 `create_all`），并在每个用例开始前清空六张业务表。
`test.log` 是 `python -m pytest -v` 的真实输出：25 passed, 1 warning（Python 3.14.3 / pytest 9.1.1）。
那条 warning 来自 starlette 对 httpx 的弃用提示，不影响结果。

## 接口

| 方法与路径 | 角色 | 说明 |
| --- | --- | --- |
| `POST /api/deposits` | finance | 押金分期到账后建账 |
| `GET /api/deposits/{deposit_id}` | 任意已认证角色 | 查询台账（受数据范围限制） |
| `POST /api/deposits/{deposit_id}/offsets` | finance / site_manager | 生成 `method=deposit_offset` 核销记录（pending_finance） |
| `POST /api/deposits/{deposit_id}/offsets/{offset_id}/confirm` | finance | 财务确认：分期置 received，押金余额减抵扣额 |
| `POST /api/deposits/{deposit_id}/refunds` | finance / site_manager | 退还申请，收款户名须与原付款户名一致 |
| `POST /api/deposits/{deposit_id}/refunds/{refund_id}/approve` | 与 `approval_level` 同角色 | 财务 / 会所负责人两级审批 |
| `POST /api/deposits/{deposit_id}/refunds/{refund_id}/execute` | finance | 记录执行日期、执行人、凭证附件 |
| `POST /api/deposits/release` | finance / site_manager | 手工发起退租/到期不续约 |
| `GET /api/finance/invoice-items?contract_id=` | finance / site_manager | 只读：开票可选分期列表（不含押金） |
| `GET /api/finance/collection-rate?contract_id=` | finance / site_manager | 只读：回款率（分子分母不含押金） |

领域异常由 `app/main.py` 统一映射为状态码，`detail` 为错误码，例如
`payee_name_mismatch`(422)、`invalid_refund_amount`(422)、`approval_incomplete`(409)、
`same_approver_both_levels`(409)、`permission_denied`(403)。

## 事件入口（两条，按 event_id + handler 幂等）

- `app/consumers/deposit_received.py`：押金分期到账 → `post_deposit()`，handler=`deposit_received`。
- `app/consumers/deposit_release_requested.py`：退租/到期不续约 → `request_release()`，handler=`release_requested`。

幂等键是 `event_dedup(event_id, handler)` 唯一约束：同一事件在同一入口重放不会重复建账、
不会重复生成核销与退还申请；同一 `event_id` 走两条入口互不干扰。
`request_release()` 先对未结清（overdue）的租金/服务费分期生成待确认核销，剩余押金生成退还申请；
手工发起（`POST /api/deposits/release`）与事件共用这段逻辑。

## 统一口径

`fee_type='deposit'` 的分期一律排除在开票可选分期列表之外，且不计入回款率的分子与分母；
回款率只统计 `fee_type IN ('rent','service_fee')`。定义只此一处：`app/services/invoicing.py`。

## 对接点

1. **S2-IAM（身份、角色与数据范围）**——当前为接口桩 `app/stubs/iam_stub.py`：
   从请求头 `X-User-Id / X-Role / X-Org-Id / X-Site-Id` 取身份，角色取值 `finance` / `site_manager`。
   真实接入时把 `get_principal()` 换成对 `IAM_BASE_URL` 的调用（`IAM_TOKEN` 作凭据），
   其余代码只依赖 `Principal`、`require_role()`、`in_scope()`。
2. **S4-FIN-001（分期）**——当前为接口桩 `app/stubs/finance.py`，读写本仓库的 `fee_items` 表：
   用到 `status`、`received_amount`、`fee_type` 三个字段，抵扣前置要求该分期 `status='overdue'`。
   本单的迁移会创建 `fee_items`；真实接入时把该表的建表迁移改为指向 S4-FIN-001 已有的表
   （本单迁移中删掉 `fee_items` 一段即可），桩函数改为调用对方接口或直读其表。

## 交付方式

代码以 **GitHub 公开仓库** 交付（本团队规则如此），随仓库提交 README 与 `test.log`。

## 证据与限制

已产出：

- `test.log`：`python -m pytest -v` 的真实输出，25 passed / 0 failed / 0 skipped，1 warning。
  5 个测试文件分别覆盖：抵扣与核销确认（含 `balance_cents` CHECK 违反断言）、户名不一致 422 与超余额 422、
  单级审批 409 与两级后 200 及同一人兼两级 409、押金不出现在开票列表且不计回款率（含两个只读路由）、事件幂等。
- `alembic upgrade head --sql`（离线，退出码 0）：生成的 DDL 含六张表与
  `CONSTRAINT ck_deposits_balance_cents_non_negative CHECK (balance_cents >= 0)`。

**已在远程 PostgreSQL 16 上实跑**（容器 `clawhunt-pg16`，日志 `evidence-server/2892_pg_evidence_v2.log`）：

- `alembic downgrade base` / `upgrade head` / `downgrade -1` / `upgrade head` / `alembic check`：
  五条命令退出码均为 0；`alembic check` 输出 `No new upgrade operations detected.`
- `psql \d deposits`：含 `"ck_deposits_balance_cents_non_negative" CHECK (balance_cents >= 0)`、
  `uq_deposits_installment` 唯一约束，以及指向它的 `ON DELETE RESTRICT` 外键。
- `psql \d event_dedup`：含 `ix_event_dedup_org_id`、`ix_event_dedup_site_id` 与 `uq_event_dedup_event_handler`。
- **测试已在 PG16 上全量运行**：`tests/conftest.py` 支持 `DEPOSIT_TEST_DATABASE_URL`；指向 PG16 上的 `clawhunt_2892` 库后先 `alembic upgrade head`（退出码 0，`alembic_version=0001_deposit_ledger`）再跑全部用例，结果 `25 passed`、退出码 0，日志见 `evidence-server/pg16_alembic_upgrade.log` 与 `evidence-server/pg16_pytest_full.log`。最新一次本地（SQLite）pytest 仍为 25 项通过，见 `repo/test.log`。
- **真库约束与并发幂等探针**：四条约束（余额 CHECK、两个唯一约束、两个 `ON DELETE RESTRICT` 外键）与并发幂等（两个线程同时确认同一笔抵扣、同时投递同一 `event_id`，各 20 轮）见 `evidence-server/pg16_constraints_probe.log` 与 `evidence-server/pg16_concurrency_idempotency.log`。

**过程中修掉的一处真实缺陷**：第一次跑 `alembic check` **失败**（exit 255，**该次失败没有留存日志**），原因是迁移建出的库与 ORM 模型不一致——
模型缺 `uq_deposits_installment` 唯一约束、三个外键缺 `ondelete=RESTRICT`、
`confirmed_at` / `executed_at` / `approved_at` 用了 naive `DateTime`，且迁移漏建 `ix_event_dedup_site_id`。
已把模型与迁移对齐（未改变库结构语义），重跑后 `alembic check` 通过。
旧日志 `evidence-server/2892_pg_evidence.log` 保留作过程记录。

其他限制：

- 测试夹具默认仍是 SQLite 内存库（本地开发用）；设置 `DEPOSIT_TEST_DATABASE_URL` 后，同一套测试已在 PostgreSQL 16 上跑过（见上面的实跑记录）。
- 本机未安装 `psycopg`（服务器 venv 已装）；`requirements.txt` 中列出它供真实环境使用。
- 事件消费者除 `handle_event()` 与 `parse_event()` 的单元测试外，`DepositReleaseConsumer.run_once()`
  已在真实 Redis（db 2）上实跑：创建消费组 → 投递 → 读取 → 处理 → ACK，以及同一 `event_id` 重复投递的去重，
  日志见 `evidence-server/redis_consumer_run_once.log` 与 `evidence-server/redis_consumer_dedup.log`；
  `run_forever()` 常驻循环未实跑。
- S2-IAM 桩要求请求头齐全，缺头返回 401；没有实现「缺头时默认 `roles=['finance']`」的免头默认值。
- 退还申请金额在发起时按「押金余额 − 已规划抵扣额」计算；若财务随后拒绝某条核销，
  退还金额需重新发起，系统不会自动重算。
- `deposit_installment_id` 的唯一约束现在迁移与 ORM 模型都已声明（此前只写在迁移里，已修）；建账幂等仍由服务层查询保证。
