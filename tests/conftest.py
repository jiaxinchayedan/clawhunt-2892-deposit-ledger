"""测试夹具。

数据库：
- 默认 SQLite 内存库 + create_all，不需要外部服务（本地开发用）；
- 设置 DEPOSIT_TEST_DATABASE_URL 后改用该库（PostgreSQL 16 实跑用）：先在目标库执行
  `alembic upgrade head` 并核对 alembic_version 已到 head（不调 create_all），
  每个用例开始前清空六张业务表。

所有测试数据均为虚构。
"""

import os
import subprocess
import sys
import uuid
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.db import get_db
from app.main import app
from app.models import Base, FeeItem
from app.services import deposit_ledger

REPO_ROOT = Path(__file__).resolve().parents[1]

TEST_DATABASE_URL = os.environ.get("DEPOSIT_TEST_DATABASE_URL", "").strip()
USE_TEST_DB = bool(TEST_DATABASE_URL)

# 六张表一次列全：TRUNCATE 在同一条语句里自行处理外键依赖。
BUSINESS_TABLES = (
    "event_dedup",
    "release_approvals",
    "release_requests",
    "writeoffs",
    "deposits",
    "fee_items",
)

ORG_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
SITE_ID = uuid.UUID("00000000-0000-4000-8000-000000000002")
CONTRACT_ID = uuid.UUID("00000000-0000-4000-8000-000000000003")

FINANCE_HEADERS = {
    "X-User-Id": "u-finance-01",
    "X-Role": "finance",
    "X-Org-Id": str(ORG_ID),
    "X-Site-Id": str(SITE_ID),
}
MANAGER_HEADERS = {
    "X-User-Id": "u-manager-01",
    "X-Role": "site_manager",
    "X-Org-Id": str(ORG_ID),
    "X-Site-Id": str(SITE_ID),
}


def _alembic_upgrade_head(url: str) -> None:
    """在目标库上执行 alembic upgrade head，并核对版本号已到 head。"""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    env = dict(os.environ, DATABASE_URL=url)
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    print("== alembic upgrade head ==")
    print((proc.stdout or proc.stderr).strip())
    if proc.returncode != 0:
        raise RuntimeError(
            f"alembic upgrade head 失败（exit={proc.returncode}）：\n{proc.stdout}\n{proc.stderr}"
        )

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    check_engine = create_engine(url)
    try:
        with check_engine.connect() as conn:
            version = conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
    finally:
        check_engine.dispose()
    print(f"alembic_version={version} head={head}")
    assert version == head, f"迁移未到 head：{version} != {head}"


def _reset_tables(engine) -> None:
    """清空六张业务表，让每个用例从干净状态开始。"""
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.exec_driver_sql("TRUNCATE TABLE " + ", ".join(BUSINESS_TABLES))
        else:
            for table in BUSINESS_TABLES:
                conn.exec_driver_sql(f"DELETE FROM {table}")


@pytest.fixture(scope="session")
def migrated_engine():
    """设置 DEPOSIT_TEST_DATABASE_URL 时返回按迁移建好表的引擎，否则返回 None。"""
    if not USE_TEST_DB:
        yield None
        return
    _alembic_upgrade_head(TEST_DATABASE_URL)
    eng = create_engine(TEST_DATABASE_URL, poolclass=NullPool)
    yield eng
    eng.dispose()


@pytest.fixture()
def session(migrated_engine):
    if migrated_engine is not None:
        engine = migrated_engine
        _reset_tables(engine)
    else:
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    s = factory()
    try:
        yield s
    finally:
        s.close()
        if migrated_engine is None:
            engine.dispose()


@pytest.fixture()
def client(session):
    def _get_db():
        yield session

    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def make_installment(
    session,
    *,
    fee_type,
    amount,
    status,
    received_amount=0,
    contract_id=CONTRACT_ID,
    due_date=None,
):
    item = FeeItem(
        org_id=ORG_ID,
        site_id=SITE_ID,
        contract_id=contract_id,
        company_name="虚构会员企业 A",
        fee_type=fee_type,
        amount=amount,
        received_amount=received_amount,
        status=status,
        due_date=due_date or date(2026, 11, 1),
        created_by="test",
    )
    session.add(item)
    session.flush()
    return item


def make_deposit(session, *, receivable=500000, received=500000, payer_name="虚构付款方 A"):
    deposit = deposit_ledger.post_deposit(
        session,
        org_id=ORG_ID,
        site_id=SITE_ID,
        contract_id=CONTRACT_ID,
        company_name="虚构会员企业 A",
        receivable_amount=receivable,
        received_amount=received,
        payer_name=payer_name,
        created_by="test",
    )
    session.flush()
    return deposit
