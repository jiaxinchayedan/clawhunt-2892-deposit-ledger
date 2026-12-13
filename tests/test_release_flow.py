"""退租/到期不续约：手工发起与 deposit.release_requested 事件消费；
以及第二条事件入口 deposit.received（押金到账）。两条入口都按 event_id + handler 幂等。"""

import json

from sqlalchemy import func, select

from app.consumers import deposit_received, deposit_release_requested as consumer
from app.models.deposit import Deposit, EventDedup, ReleaseRequest, Writeoff
from app.services import deposit_ledger
from app.stubs import finance
from tests.conftest import CONTRACT_ID, ORG_ID, SITE_ID, make_deposit, make_installment


def _event(event_id="evt-0001"):
    return {
        "event_id": event_id,
        "contract_id": str(CONTRACT_ID),
        "org_id": str(ORG_ID),
        "site_id": str(SITE_ID),
    }


def _received_event(event_id="evt-1001", installment_id=None):
    payload = {
        "event_id": event_id,
        "contract_id": str(CONTRACT_ID),
        "org_id": str(ORG_ID),
        "site_id": str(SITE_ID),
        "company_name": "虚构会员企业 A",
        "receivable_amount": 500000,
        "received_amount": 500000,
        "payer_name": "虚构付款方 A",
    }
    if installment_id is not None:
        payload["deposit_installment_id"] = str(installment_id)
    return payload


def test_manual_release_creates_offset_and_refund(session):
    deposit = make_deposit(session)
    make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="overdue")
    session.commit()

    result = deposit_ledger.request_release(
        session, contract_id=CONTRACT_ID, org_id=ORG_ID, requested_by="u-manager-01"
    )
    session.commit()

    assert len(result.offsets) == 1
    assert result.offsets[0].method == "deposit_offset"
    assert result.offsets[0].status == "pending_finance"
    assert result.offsets[0].amount == 120000
    assert result.refund is not None
    assert result.refund.amount == 380000
    assert result.refund.payee_name == deposit.payer_name
    assert result.refund.status == "pending_approval"
    # 核销待财务确认，余额此时不变
    assert deposit.balance_cents == 500000


def test_consumer_event_is_idempotent(session):
    make_deposit(session)
    make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="overdue")
    session.commit()

    first = consumer.handle_event(session, _event())
    session.commit()
    assert first.skipped is False

    second = consumer.handle_event(session, _event())
    session.commit()
    assert second.skipped is True

    assert session.scalar(select(func.count()).select_from(Writeoff)) == 1
    assert session.scalar(select(func.count()).select_from(ReleaseRequest)) == 1
    assert session.scalar(select(func.count()).select_from(EventDedup)) == 1


def test_deposit_received_event_is_idempotent(session):
    item = make_installment(
        session, fee_type=finance.FEE_TYPE_DEPOSIT, amount=500000, status="pending"
    )
    session.commit()

    first = deposit_received.handle_event(session, _received_event(installment_id=item.id))
    session.commit()
    assert first.skipped is False
    assert first.deposit is not None
    assert first.deposit.status == "held"

    second = deposit_received.handle_event(session, _received_event(installment_id=item.id))
    session.commit()
    assert second.skipped is True

    assert session.scalar(select(func.count()).select_from(Deposit)) == 1
    assert session.scalar(select(func.count()).select_from(EventDedup)) == 1
    session.refresh(item)
    assert item.status == "received"


def test_same_event_id_different_handler_is_not_deduped(session):
    """幂等键是 event_id + handler：同一 event_id 走两条入口互不干扰。"""
    make_deposit(session)
    session.commit()

    deposit_received.handle_event(session, _received_event(event_id="evt-shared"))
    session.commit()
    result = consumer.handle_event(session, _event(event_id="evt-shared"))
    session.commit()

    assert result.skipped is False
    assert session.scalar(select(func.count()).select_from(EventDedup)) == 2


def test_parse_event_decodes_bytes_and_payload():
    fields = {b"payload": json.dumps(_event("evt-0002")).encode()}

    parsed = consumer.parse_event(fields)

    assert parsed["payload"]["event_id"] == "evt-0002"


def test_post_deposit_is_idempotent_per_installment(session):
    item = make_installment(
        session, fee_type=finance.FEE_TYPE_DEPOSIT, amount=500000, status="pending"
    )
    session.commit()

    first = deposit_ledger.post_deposit(
        session,
        org_id=ORG_ID,
        site_id=SITE_ID,
        contract_id=CONTRACT_ID,
        company_name="虚构会员企业 A",
        receivable_amount=500000,
        received_amount=500000,
        payer_name="虚构付款方 A",
        created_by="test",
        deposit_installment_id=item.id,
    )
    second = deposit_ledger.post_deposit(
        session,
        org_id=ORG_ID,
        site_id=SITE_ID,
        contract_id=CONTRACT_ID,
        company_name="虚构会员企业 A",
        receivable_amount=500000,
        received_amount=500000,
        payer_name="虚构付款方 A",
        created_by="test",
        deposit_installment_id=item.id,
    )
    session.commit()

    assert first.id == second.id
    assert first.status == "held"
    assert item.status == "received"
