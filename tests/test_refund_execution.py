"""验收标准 3：缺少任一级审批时不能标记为已执行；两级必须由不同的人审批。"""

from datetime import datetime, timezone

from app import clock
from tests.conftest import FINANCE_HEADERS, MANAGER_HEADERS, ORG_ID, SITE_ID, make_deposit

SAME_PERSON_MANAGER_HEADERS = {
    "X-User-Id": "u-finance-01",  # 与财务审批同一个人
    "X-Role": "site_manager",
    "X-Org-Id": str(ORG_ID),
    "X-Site-Id": str(SITE_ID),
}


def _create_refund(client, deposit):
    response = client.post(
        f"/api/deposits/{deposit.id}/refunds",
        json={"amount": 200000, "payee_name": "虚构付款方 A"},
        headers=FINANCE_HEADERS,
    )
    assert response.status_code == 200
    return response.json()["id"]


def _approve(client, deposit_id, refund_id, level, headers):
    return client.post(
        f"/api/deposits/{deposit_id}/refunds/{refund_id}/approve",
        json={"approval_level": level},
        headers=headers,
    )


def _execute(client, deposit_id, refund_id):
    return client.post(
        f"/api/deposits/{deposit_id}/refunds/{refund_id}/execute",
        json={"voucher_attachment_key": "vouchers/2026-12-13/bank-0001.pdf"},
        headers=FINANCE_HEADERS,
    )


def test_execute_blocked_without_both_approvals(client, session):
    deposit = make_deposit(session)
    session.commit()
    refund_id = _create_refund(client, deposit)

    assert _approve(client, deposit.id, refund_id, "finance", FINANCE_HEADERS).status_code == 200

    response = _execute(client, deposit.id, refund_id)

    assert response.status_code == 409
    assert response.json()["detail"] == "approval_incomplete"
    session.refresh(deposit)
    assert deposit.balance_cents == 500000


def test_execute_with_both_approvals(client, session, monkeypatch):
    frozen = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clock, "now", lambda: frozen)

    deposit = make_deposit(session)
    session.commit()
    refund_id = _create_refund(client, deposit)

    assert _approve(client, deposit.id, refund_id, "finance", FINANCE_HEADERS).status_code == 200
    assert _approve(client, deposit.id, refund_id, "site_manager", MANAGER_HEADERS).status_code == 200

    response = _execute(client, deposit.id, refund_id)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "executed"
    assert body["executed_at"] is not None
    assert body["executed_by"] == "u-finance-01"
    assert body["voucher_attachment_key"] == "vouchers/2026-12-13/bank-0001.pdf"
    assert datetime.fromisoformat(body["executed_at"]).replace(tzinfo=timezone.utc) == frozen

    session.refresh(deposit)
    assert deposit.balance_cents == 300000
    assert deposit.status == "partially_released"


def test_same_person_cannot_approve_both_levels(client, session):
    deposit = make_deposit(session)
    session.commit()
    refund_id = _create_refund(client, deposit)

    assert _approve(client, deposit.id, refund_id, "finance", FINANCE_HEADERS).status_code == 200

    response = _approve(client, deposit.id, refund_id, "site_manager", SAME_PERSON_MANAGER_HEADERS)

    assert response.status_code == 409
    assert response.json()["detail"] == "same_approver_both_levels"

    # 第二级未通过，执行仍然被拒
    execute_response = _execute(client, deposit.id, refund_id)
    assert execute_response.status_code == 409
    assert execute_response.json()["detail"] == "approval_incomplete"
    session.refresh(deposit)
    assert deposit.balance_cents == 500000


def test_site_manager_cannot_approve_finance_level(client, session):
    deposit = make_deposit(session)
    session.commit()
    refund_id = _create_refund(client, deposit)

    response = _approve(client, deposit.id, refund_id, "finance", MANAGER_HEADERS)

    assert response.status_code == 403
    assert response.json()["detail"] == "permission_denied"
