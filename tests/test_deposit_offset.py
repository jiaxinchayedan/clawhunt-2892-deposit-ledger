"""验收标准 1：押金抵扣 1 期逾期租金后，该期为 received，押金余额 = 原押金 − 抵扣额。
另含 deposits.balance_cents 的 CHECK 约束断言。"""

import pathlib

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.deposit import Deposit, Writeoff, WriteoffStatus
from app.services import deposit_ledger
from app.stubs import finance
from tests.conftest import CONTRACT_ID, ORG_ID, SITE_ID, make_deposit, make_installment

MIGRATION = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0001_deposit_ledger.py"


def test_offset_marks_installment_received_and_reduces_balance(session):
    deposit = make_deposit(session, receivable=500000, received=500000)
    rent = make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="overdue")

    writeoff = deposit_ledger.apply_offset(
        session,
        deposit_id=deposit.id,
        installment_id=rent.id,
        amount=120000,
        created_by="u-finance-01",
    )
    session.commit()

    assert writeoff.method == "deposit_offset"
    assert writeoff.status == WriteoffStatus.PENDING_FINANCE

    deposit_ledger.confirm_offset(
        session, deposit_id=deposit.id, offset_id=writeoff.id, confirmed_by="u-finance-01"
    )
    session.commit()

    assert writeoff.status == WriteoffStatus.CONFIRMED
    assert rent.status == "received"
    assert rent.received_amount == 120000
    assert deposit.balance_cents == 380000
    assert deposit.balance_cents == 500000 - writeoff.amount
    assert deposit.status == "held"


def test_balance_unchanged_before_finance_confirmation(session):
    deposit = make_deposit(session)
    rent = make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="overdue")

    deposit_ledger.apply_offset(
        session, deposit_id=deposit.id, installment_id=rent.id, amount=120000, created_by="u-finance-01"
    )
    session.commit()

    assert rent.status == "overdue"
    assert rent.received_amount == 0
    assert deposit.balance_cents == 500000


def test_offset_rejects_non_overdue_installment(session):
    from app.errors import InvalidOffset

    deposit = make_deposit(session)
    rent = make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="received")

    with pytest.raises(InvalidOffset):
        deposit_ledger.apply_offset(
            session,
            deposit_id=deposit.id,
            installment_id=rent.id,
            amount=1000,
            created_by="u-finance-01",
        )


def test_offset_rejects_amount_over_balance(session):
    from app.errors import InvalidOffset

    deposit = make_deposit(session, receivable=100000, received=100000)
    rent = make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=200000, status="overdue")

    with pytest.raises(InvalidOffset):
        deposit_ledger.apply_offset(
            session,
            deposit_id=deposit.id,
            installment_id=rent.id,
            amount=150000,
            created_by="u-finance-01",
        )


def test_second_offset_on_same_installment_is_rejected_at_apply(session):
    """同一分期两次核销：第二次超过未结清额必须在发起时被拒绝。"""
    from app.errors import InvalidOffset

    deposit = make_deposit(session, receivable=500000, received=500000)
    rent = make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="overdue")

    first = deposit_ledger.apply_offset(
        session,
        deposit_id=deposit.id,
        installment_id=rent.id,
        amount=100000,
        created_by="u-finance-01",
    )
    session.commit()

    with pytest.raises(InvalidOffset):
        deposit_ledger.apply_offset(
            session,
            deposit_id=deposit.id,
            installment_id=rent.id,
            amount=100000,
            created_by="u-finance-01",
        )
    session.rollback()

    deposit_ledger.confirm_offset(
        session, deposit_id=deposit.id, offset_id=first.id, confirmed_by="u-finance-01"
    )
    session.commit()

    assert rent.received_amount == 100000
    assert deposit.balance_cents == 400000


def test_confirm_offset_rejects_when_installment_outstanding_insufficient(session):
    """确认时再守一次口径：分期未结清额不足必须拒绝，不能先占后退。"""
    from app.errors import InvalidOffset

    deposit = make_deposit(session, receivable=500000, received=500000)
    rent = make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="overdue")

    first = deposit_ledger.apply_offset(
        session,
        deposit_id=deposit.id,
        installment_id=rent.id,
        amount=100000,
        created_by="u-finance-01",
    )
    # 绕过 apply_offset 直接落一条待确认核销，模拟旧数据/并发重放
    second = Writeoff(
        org_id=deposit.org_id,
        site_id=deposit.site_id,
        deposit_id=deposit.id,
        installment_id=rent.id,
        amount=100000,
        method="deposit_offset",
        status=WriteoffStatus.PENDING_FINANCE,
        created_by="u-finance-01",
    )
    session.add(second)
    session.commit()

    deposit_ledger.confirm_offset(
        session, deposit_id=deposit.id, offset_id=first.id, confirmed_by="u-finance-01"
    )
    session.commit()

    with pytest.raises(InvalidOffset):
        deposit_ledger.confirm_offset(
            session, deposit_id=deposit.id, offset_id=second.id, confirmed_by="u-finance-01"
        )
    session.rollback()

    assert rent.received_amount == 100000
    assert rent.status == "overdue"
    assert deposit.balance_cents == 400000


def test_balance_cents_check_constraint_rejects_negative(session):
    """balance_cents 的 CHECK（ck_deposits_balance_cents_non_negative）在库层面生效。"""
    deposit = Deposit(
        org_id=ORG_ID,
        site_id=SITE_ID,
        contract_id=CONTRACT_ID,
        company_name="虚构会员企业 A",
        receivable_amount=100000,
        received_amount=100000,
        balance_cents=-1,
        status="held",
        payer_name="虚构付款方 A",
        created_by="test",
    )
    session.add(deposit)
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_balance_cents_check_declared_in_model_and_migration():
    """模型与迁移都声明了 balance_cents 的 CHECK，名称一致。"""
    from sqlalchemy.schema import CreateTable
    from sqlalchemy.dialects import postgresql

    ddl = str(CreateTable(Deposit.__table__).compile(dialect=postgresql.dialect()))
    assert "balance_cents >= 0" in ddl
    assert "ck_deposits_balance_cents_non_negative" in ddl

    migration = MIGRATION.read_text(encoding="utf-8")
    assert "balance_cents" in migration
    assert "ck_deposits_balance_cents_non_negative" in migration
