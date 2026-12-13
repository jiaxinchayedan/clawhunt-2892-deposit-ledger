"""验收标准 2：收款户名与原付款户名不一致的退还申请返回 422；超余额也返回 422。"""

from sqlalchemy import func, select

from app.models.deposit import ReleaseRequest
from tests.conftest import FINANCE_HEADERS, make_deposit


def test_refund_rejects_mismatched_payee_name(client, session):
    deposit = make_deposit(session, payer_name="虚构付款方 A")
    session.commit()

    response = client.post(
        f"/api/deposits/{deposit.id}/refunds",
        json={"amount": 380000, "payee_name": "虚构收款方 B"},
        headers=FINANCE_HEADERS,
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "payee_name_mismatch"
    # 不落库：没有留下退还申请草稿记录
    assert session.scalar(select(func.count()).select_from(ReleaseRequest)) == 0


def test_refund_created_when_payee_name_matches(client, session):
    deposit = make_deposit(session, payer_name="虚构付款方 A")
    session.commit()

    response = client.post(
        f"/api/deposits/{deposit.id}/refunds",
        json={"amount": 380000, "payee_name": "虚构付款方 A"},
        headers=FINANCE_HEADERS,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["amount"] == 380000
    assert body["payee_name"] == "虚构付款方 A"
    assert body["status"] == "pending_approval"
    assert body["executed_at"] is None


def test_refund_rejects_amount_over_balance(client, session):
    deposit = make_deposit(session, receivable=100000, received=100000)
    session.commit()

    response = client.post(
        f"/api/deposits/{deposit.id}/refunds",
        json={"amount": 200000, "payee_name": "虚构付款方 A"},
        headers=FINANCE_HEADERS,
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "invalid_refund_amount"
