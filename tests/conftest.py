"""测试夹具：SQLite 内存库 + create_all（本环境无 PostgreSQL 服务）。

所有测试数据均为虚构。
"""

import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import get_db
from app.main import app
from app.models import Base, FeeItem
from app.services import deposit_ledger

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


@pytest.fixture()
def session():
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
