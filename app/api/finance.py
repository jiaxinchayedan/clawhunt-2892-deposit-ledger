"""只读路由：开票可选分期与回款率。

押金隔离的验证入口：押金分期（fee_type='deposit'）既不出现在 invoice-items，
也不计入 collection-rate 的分子与分母。口径定义在 app/services/invoicing.py。
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deposits import current_principal
from app.db import get_db
from app.errors import PermissionDenied
from app.services import invoicing
from app.stubs import finance, iam_stub
from app.stubs.iam_stub import ROLE_FINANCE, ROLE_SITE_MANAGER, Principal

router = APIRouter(prefix="/api/finance", tags=["finance"])


def _assert_scope(principal: Principal, contract_id: uuid.UUID, session: Session) -> None:
    """合同下所有分期都必须在 principal 的数据范围内。"""
    for item in finance.list_contract_installments(session, contract_id):
        if not iam_stub.in_scope(principal, org_id=item.org_id, site_id=item.site_id):
            raise PermissionDenied(f"合同 {contract_id} 不在数据范围内")


def _item_dict(item) -> dict:
    return {
        "id": str(item.id),
        "contract_id": str(item.contract_id),
        "fee_type": item.fee_type,
        "amount": item.amount,
        "received_amount": item.received_amount,
        "status": item.status,
        "due_date": item.due_date.isoformat() if item.due_date else None,
    }


@router.get("/invoice-items")
def invoice_items(
    contract_id: uuid.UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    """开票可选分期列表：不含 fee_type='deposit'。"""
    iam_stub.require_role(principal, ROLE_FINANCE, ROLE_SITE_MANAGER)
    _assert_scope(principal, contract_id, session)
    items = invoicing.list_invoiceable_installments(session, contract_id)
    return {"contract_id": str(contract_id), "items": [_item_dict(i) for i in items]}


@router.get("/collection-rate")
def collection_rate(
    contract_id: uuid.UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    """回款率：分子分母只统计 fee_type IN ('rent','service_fee')。"""
    iam_stub.require_role(principal, ROLE_FINANCE, ROLE_SITE_MANAGER)
    _assert_scope(principal, contract_id, session)
    rate = invoicing.collection_rate(session, contract_id)
    return {
        "contract_id": str(contract_id),
        "numerator": rate.numerator,
        "denominator": rate.denominator,
        "rate": rate.rate,
    }
