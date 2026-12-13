"""验收标准 4：押金分期不出现在开票可选分期列表中，也不计入回款率。
含两个只读路由 GET /api/finance/invoice-items 与 GET /api/finance/collection-rate。"""

from app.services import invoicing
from app.stubs import finance
from tests.conftest import CONTRACT_ID, FINANCE_HEADERS, make_installment


def _seed(session):
    make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="received", received_amount=120000)
    make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="overdue")
    make_installment(session, fee_type=finance.FEE_TYPE_DEPOSIT, amount=500000, status="received", received_amount=500000)
    session.commit()


def test_deposit_installment_excluded_from_invoice_list(session):
    make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="received", received_amount=120000)
    make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="overdue")
    make_installment(session, fee_type=finance.FEE_TYPE_DEPOSIT, amount=500000, status="received", received_amount=500000)

    items = invoicing.list_invoiceable_installments(session, CONTRACT_ID)

    assert len(items) == 2
    assert all(item.fee_type != "deposit" for item in items)


def test_collection_rate_excludes_deposit(session):
    make_installment(session, fee_type=finance.FEE_TYPE_RENT, amount=120000, status="received", received_amount=120000)
    make_installment(session, fee_type=finance.FEE_TYPE_SERVICE_FEE, amount=80000, status="overdue")
    make_installment(session, fee_type=finance.FEE_TYPE_DEPOSIT, amount=500000, status="received", received_amount=500000)

    rate = invoicing.collection_rate(session, CONTRACT_ID)

    assert rate.numerator == 120000
    assert rate.denominator == 200000


def test_invoice_items_route_excludes_deposit(client, session):
    _seed(session)

    response = client.get(
        "/api/finance/invoice-items", params={"contract_id": str(CONTRACT_ID)}, headers=FINANCE_HEADERS
    )

    assert response.status_code == 200
    body = response.json()
    assert body["contract_id"] == str(CONTRACT_ID)
    assert len(body["items"]) == 2
    assert all(item["fee_type"] != "deposit" for item in body["items"])


def test_collection_rate_route_excludes_deposit(client, session):
    _seed(session)

    response = client.get(
        "/api/finance/collection-rate", params={"contract_id": str(CONTRACT_ID)}, headers=FINANCE_HEADERS
    )

    assert response.status_code == 200
    body = response.json()
    assert body["numerator"] == 120000
    assert body["denominator"] == 240000
    assert body["rate"] == 0.5
