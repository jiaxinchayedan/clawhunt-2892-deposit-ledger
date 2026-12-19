# 押金台账：收取、抵扣与退还记录（订单 2892）交付说明

## 做了什么

交付一套押金专用台账：押金分期到账后独立建账；退租或到期不续约时先用押金抵扣未结清的租金/服务费（生成待财务确认的核销记录），剩余部分生成退还申请，经财务与会所负责人两级审批后由财务登记执行。押金与普通回款分账：不进开票可选分期、不计入回款率。

- 六张表：`deposits` / `writeoffs` / `release_requests` / `fee_items` 四张业务表，加 `release_approvals`（`release_request_id + approval_level` 唯一）与 `event_dedup`（`event_id + handler` 唯一）两张辅助表；`deposits.balance_cents` 带 `CHECK (balance_cents >= 0)`。
- 押金台账 REST 端点（`app/api/deposits.py`）：建账、查询、发起抵扣、财务确认、退还申请、审批、执行、手工发起退租。
- 两个只读路由（`app/api/finance.py`）：`GET /api/finance/invoice-items`、`GET /api/finance/collection-rate`。
- 两条事件入口（`app/consumers/deposit_received.py`、`app/consumers/deposit_release_requested.py`），按 `event_id + handler` 幂等；手工发起与事件共用同一段退租逻辑。
- 一个 Alembic 迁移（`migrations/versions/0001_deposit_ledger.py`）与 5 个 pytest 文件（25 项测试）。

技术栈为 Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic，迁移按 PostgreSQL 16 编写；金额一律以「分」存整数；业务表统一含 id(UUID)、org_id、site_id、created_at、created_by、updated_at、deleted_at；配置与密钥只从环境变量读取。测试数据全部虚构，交付物中不出现客户名称。代码以 GitHub 公开仓库交付，随仓库提交 README 与 `test.log`。

## 逐条验收对照

1) **押金抵扣 1 期逾期租金后，该期为 received，押金余额 = 原押金 − 抵扣额**
   怎么满足：`apply_offset()` 只生成 `method=deposit_offset`、`status=pending_finance` 的核销记录，不动余额与分期状态；财务调用 `confirm_offset()` 后才把分期置 `received` 并从 `balance_cents` 减去抵扣额。同一分期上已发起未确认的核销金额计入占用，超出未结清额即拒绝；确认时再按未结清额复检一次。
   证据：`repo/app/services/deposit_ledger.py:190`（`apply_offset`）、`:233`（`confirm_offset`）、`:178`（`_pending_offset_amount`）；`repo/tests/test_deposit_offset.py:17`（确认后 `rent.status=='received'`、`balance_cents==380000`、`== 500000 - writeoff.amount`）、`:46`（确认前余额与分期状态不变）、`:92` 与 `:127`（同一分期重复核销被拒）；`repo/test.log`（25 passed）。

2) **收款户名与原付款户名不一致的退还申请返回 422**
   怎么满足：`create_refund()` 比对 `payee_name` 与 `deposits.payer_name`，不一致即抛 `DepositPayeeMismatch`（`http_status=422`、`code=payee_name_mismatch`），不落库；金额超过押金余额同样 422（`invalid_refund_amount`）。
   证据：`repo/app/services/deposit_ledger.py:267`、`repo/app/errors.py:57`、`repo/app/main.py`（领域异常统一映射为状态码 + `detail`）；`repo/tests/test_deposit_refund.py:9`（422、`detail=='payee_name_mismatch'`、`release_requests` 行数为 0）、`:25`（同名返回 200、状态 `pending_approval`）、`:43`（超余额 422）。

3) **缺少任一级审批时不能标记为已执行**
   怎么满足：`execute_refund()` 汇总 `release_approvals` 中已通过的级别，缺任一级抛 `ApprovalIncomplete`（409，`approval_incomplete`）；两级审批人必须不同，同一人兼两级抛 `SameApproverBothLevels`（409），`approve_refund()` 侧同样拦截。
   证据：`repo/app/services/deposit_ledger.py:377`（`execute_refund`）、`:334`（`approve_refund`）、`repo/app/errors.py:72` 与 `:77`；`repo/tests/test_refund_execution.py:42`（仅财务一级 → execute 409 且余额不变）、`:57`（两个不同用户各批一级 → 200、`status=='executed'`）、`:83`（同一人批第二级 → 409，随后 execute 仍 409）、`:103`（会所负责人批财务级 → 403）。

4) **押金分期不出现在开票可选分期列表中**
   怎么满足：口径只定义在 `app/services/invoicing.py` 一处——`fee_type='deposit'` 的分期被排除出 `list_invoiceable_installments()`，回款率分子分母只统计 `fee_type IN ('rent','service_fee')`；两个只读路由直接调用这两个函数。
   证据：`repo/app/services/invoicing.py:16` 与 `:36`、`repo/app/api/finance.py`（`/invoice-items`、`/collection-rate`）；`repo/tests/test_invoicing.py:16`（同合同 2 期租金 + 1 期押金 → 列表 2 条且无 `deposit`）、`:38`（路由返回 2 条）、`:52`（路由回款率分子 120000、分母 240000、rate 0.5，押金 500000 未计入）。

## 运行与验证

```bash
export DATABASE_URL='postgresql+psycopg://user:pass@host:5432/db'
alembic upgrade head
uvicorn app.main:app
python -m pytest -v
```

已实际执行并留有输出：

- `python -m pytest`（本地，SQLite 内存库）：**25 passed**，1 warning（starlette 对 httpx 的弃用提示），输出见 `repo/test.log`。测试夹具默认使用 SQLite 内存库（`repo/tests/conftest.py`）；设置 `DEPOSIT_TEST_DATABASE_URL` 后改为在指定库上先跑 `alembic upgrade head`、核对版本已到 head，再跑用例。
- **PostgreSQL 16 全量用例**（容器 `clawhunt-pg16`，本单专用库 `clawhunt_2892`）：空库 → `alembic upgrade head`（退出码 0，`alembic_version=0001_deposit_ledger`）→ `python -m pytest -vv -s`，结果 **25 passed / 0 failed / 0 skipped，退出码 0**，日志 `evidence-server/pg16_alembic_upgrade.log`、`evidence-server/pg16_pytest_full.log`。
- **真库约束探针**（`evidence-server/pg16_constraints_probe.log`）：`ck_deposits_balance_cents_non_negative`（插入与更新负余额均被拒，sqlstate 23514）、`uq_deposits_installment` 与 `uq_event_dedup_event_handler`（重复插入被拒，sqlstate 23505）、`writeoffs_deposit_id_fkey` 与 `release_requests_deposit_id_fkey`（删除有子记录的押金被拒，sqlstate 23503）；删除无子记录的押金成功，说明拒绝确实来自 RESTRICT 外键。
- **并发幂等探针**（`evidence-server/pg16_concurrency_idempotency.log`）：两个线程同时确认同一笔抵扣 20 轮，最终状态均为余额只扣一次（balance=380000、分期 received=120000、核销 1 条）——注意这一项两个线程都提交了事务，最终一致来自应用层先读后写（写绝对值），库层没有针对重复确认的行锁或唯一约束；两个线程同时投递同一 `event_id` 20 轮，均为核销 1 条 + 退还申请 1 条 + `event_dedup` 1 条，20 轮都由 `uq_event_dedup_event_handler`（23505）挡下输家并整体回滚。
- **Redis 消费者实跑**（Redis 7，db 2，流 `deposit.release_requested`、组 `deposit-ledger`；日志 `evidence-server/redis_consumer_run_once.log`、`evidence-server/redis_consumer_dedup.log`）：创建消费组 → `XADD` 投递 → `run_once()` 用 `XREADGROUP` 读取 → `handle_event` 处理（`skipped=False`，生成 1 条核销与 1 条退还申请）→ `XACK` 返回 1，`XPENDING` 归零；同一 `event_id` 再投递一次，`handle_event` 返回 `skipped=True`，库内行数不变。
- **README 同步**：`repo/README.md` 相对上一版（提交 `866daa3`）的实际改动为：三处已失效的表述（「测试未在 PostgreSQL 16 上运行」「`run_once()` 未实跑」「同一套测试没有在 PG16 上跑过」）改写为已实跑记录；新增 `DEPOSIT_TEST_DATABASE_URL` 环境变量表行及「测试」一节对该变量的说明；新增「真库约束与并发幂等探针」条目；并把两处 `test.log` 的 `23 passed` 表述更正为 `25 passed`。代码、测试与迁移未改动。
- 迁移往返与 `alembic check`（PostgreSQL 16，日志 `evidence-server/2892_pg_evidence_v2.log`）：`downgrade base` / `upgrade head` / `downgrade -1` / `upgrade head` / `alembic check` 五条命令**退出码均为 0**，`alembic check` 输出 `No new upgrade operations detected.`。
- `psql \d deposits`：含 `"ck_deposits_balance_cents_non_negative" CHECK (balance_cents >= 0)`、`uq_deposits_installment` 唯一约束，以及 `release_requests` / `writeoffs` 指向它的 `ON DELETE RESTRICT` 外键。
- `psql \d event_dedup`：含 `uq_event_dedup_event_handler` 唯一约束与 `ix_event_dedup_org_id`、`ix_event_dedup_site_id` 索引。

## 已知限制

- S2-IAM 与 S4-FIN-001 分期目前是接口桩（`app/stubs/iam_stub.py`、`app/stubs/finance.py`），生产接入时按 README「对接点」一节替换对应函数。
- 事件消费者的 `run_once()` 已在真实 Redis 上实跑（读取 → 处理 → ACK 全过程与同一 `event_id` 的去重，日志 `evidence-server/redis_consumer_run_once.log`、`evidence-server/redis_consumer_dedup.log`）；`run_forever()` 常驻循环未实跑，部署时按 `REDIS_URL` 启用消费组。
- 退还申请金额在发起时按「押金余额 − 已发起核销额」一次算定，之后余额变化不会自动重算已发起的申请。

## 回滚方式

- 数据库：`alembic downgrade -1` 回退本单迁移，`downgrade()` 按 `event_dedup` → `release_approvals` → `release_requests` → `writeoffs` → `deposits` → `fee_items` 逆序删表；本迁移为首个版本（`down_revision=None`），回退后库中不留本单任何表。该命令已在 PostgreSQL 16 上实跑，退出码 0。
- 应用：本单为独立新增模块，回滚只需在 `app/main.py` 中摘掉 `deposits_router` 与 `finance_router` 两行 `include_router`，并停用两个消费者；不涉及对既有表的数据改写。
- 数据：本单不修改任何既有业务表；`fee_items` 为本单自建替身表，删除不影响其他工单。
