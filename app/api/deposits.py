"""押金台账接口。领域异常由 app.main 的异常处理器统一映射为状态码与 detail。"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.services import deposit_ledger
from app.stubs import iam_stub
from app.stubs.iam_stub import ROLE_FINANCE, ROLE_SITE_MANAGER, Principal

router = APIRouter(prefix="/api/deposits", tags=["deposits"])


def current_principal(
    x_user_id: Annotated[str | None, Header()] = None,
    x_role: Annotated[str | None, Header()] = None,
    x_org_id: Annotated[str | None, Header()] = None,
    x_site_id: Annotated[str | None, Header()] = None,
) -> Principal:
    return iam_stub.get_principal(
        {"X-User-Id": x_user_id, "X-Role": x_role, "X-Org-Id": x_org_id, "X-Site-Id": x_site_id}
    )


class DepositCreate(BaseModel):
    contract_id: uuid.UUID
    company_name: str
    receivable_amount: int = Field(ge=0, description="应收押金（分）")
    received_amount: int = Field(ge=0, description="已收押金（分）")
    payer_name: str
    site_id: uuid.UUID | None = None
    deposit_installment_id: uuid.UUID | None = None


class OffsetCreate(BaseModel):
    installment_id: uuid.UUID
    amount: int = Field(gt=0, description="抵扣金额（分）")
    note: str | None = None


class RefundCreate(BaseModel):
    amount: int = Field(gt=0, description="退还金额（分）")
    payee_name: str
    reason: str | None = None


class ApproveCreate(BaseModel):
    approval_level: str


class ExecuteCreate(BaseModel):
    voucher_attachment_key: str


class ReleaseCreate(BaseModel):
    contract_id: uuid.UUID


def _scope_check(principal: Principal, deposit) -> None:
    from app.errors import DepositNotFound

    if not iam_stub.in_scope(principal, org_id=deposit.org_id, site_id=deposit.site_id):
        raise DepositNotFound(str(deposit.id))


@router.post("")
def create_deposit(
    body: DepositCreate,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    iam_stub.require_role(principal, ROLE_FINANCE)
    deposit = deposit_ledger.post_deposit(
        session,
        org_id=principal.org_id,
        site_id=body.site_id,
        contract_id=body.contract_id,
        company_name=body.company_name,
        receivable_amount=body.receivable_amount,
        received_amount=body.received_amount,
        payer_name=body.payer_name,
        deposit_installment_id=body.deposit_installment_id,
        created_by=principal.user_id,
    )
    session.commit()
    return _deposit_dict(deposit)


@router.get("/{deposit_id}")
def get_deposit(
    deposit_id: uuid.UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    deposit = deposit_ledger.get_deposit_for_read(session, deposit_id)
    _scope_check(principal, deposit)
    return _deposit_dict(deposit)


@router.post("/{deposit_id}/offsets")
def create_offset(
    deposit_id: uuid.UUID,
    body: OffsetCreate,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    iam_stub.require_role(principal, ROLE_FINANCE, ROLE_SITE_MANAGER)
    deposit = deposit_ledger.get_deposit_for_read(session, deposit_id)
    _scope_check(principal, deposit)
    offset = deposit_ledger.apply_offset(
        session,
        deposit_id=deposit_id,
        installment_id=body.installment_id,
        amount=body.amount,
        created_by=principal.user_id,
        note=body.note,
    )
    session.commit()
    return _offset_dict(offset)


@router.post("/{deposit_id}/offsets/{offset_id}/confirm")
def confirm_offset(
    deposit_id: uuid.UUID,
    offset_id: uuid.UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    iam_stub.require_role(principal, ROLE_FINANCE)
    deposit = deposit_ledger.get_deposit_for_read(session, deposit_id)
    _scope_check(principal, deposit)
    offset = deposit_ledger.confirm_offset(
        session, deposit_id=deposit_id, offset_id=offset_id, confirmed_by=principal.user_id
    )
    session.commit()
    return _offset_dict(offset)


@router.post("/{deposit_id}/refunds")
def create_refund(
    deposit_id: uuid.UUID,
    body: RefundCreate,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    iam_stub.require_role(principal, ROLE_FINANCE, ROLE_SITE_MANAGER)
    deposit = deposit_ledger.get_deposit_for_read(session, deposit_id)
    _scope_check(principal, deposit)
    refund = deposit_ledger.create_refund(
        session,
        deposit_id=deposit_id,
        amount=body.amount,
        payee_name=body.payee_name,
        created_by=principal.user_id,
        reason=body.reason,
    )
    session.commit()
    return _refund_dict(refund)


@router.post("/{deposit_id}/refunds/{refund_id}/approve")
def approve_refund(
    deposit_id: uuid.UUID,
    refund_id: uuid.UUID,
    body: ApproveCreate,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    # 审批人只能批自己这一级：角色必须与 approval_level 一致
    iam_stub.require_role(principal, body.approval_level)
    deposit = deposit_ledger.get_deposit_for_read(session, deposit_id)
    _scope_check(principal, deposit)
    approval = deposit_ledger.approve_refund(
        session,
        deposit_id=deposit_id,
        refund_id=refund_id,
        approval_level=body.approval_level,
        approved_by=principal.user_id,
    )
    session.commit()
    return {
        "release_request_id": str(approval.release_request_id),
        "approval_level": approval.approval_level,
        "status": approval.status,
        "approved_by": approval.approved_by,
    }


@router.post("/{deposit_id}/refunds/{refund_id}/execute")
def execute_refund(
    deposit_id: uuid.UUID,
    refund_id: uuid.UUID,
    body: ExecuteCreate,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    iam_stub.require_role(principal, ROLE_FINANCE)
    deposit = deposit_ledger.get_deposit_for_read(session, deposit_id)
    _scope_check(principal, deposit)
    refund = deposit_ledger.execute_refund(
        session,
        deposit_id=deposit_id,
        refund_id=refund_id,
        executed_by=principal.user_id,
        voucher_attachment_key=body.voucher_attachment_key,
    )
    session.commit()
    return _refund_dict(refund)


@router.post("/release")
def release(
    body: ReleaseCreate,
    principal: Annotated[Principal, Depends(current_principal)],
    session: Annotated[Session, Depends(get_db)],
):
    """手工发起退租/到期不续约。与事件消费者共用 request_release()。"""
    iam_stub.require_role(principal, ROLE_FINANCE, ROLE_SITE_MANAGER)
    result = deposit_ledger.request_release(
        session,
        contract_id=body.contract_id,
        org_id=principal.org_id,
        site_id=principal.site_id,
        requested_by=principal.user_id,
    )
    session.commit()
    return {
        "deposit": _deposit_dict(result.deposit),
        "offsets": [_offset_dict(o) for o in result.offsets],
        "refund": _refund_dict(result.refund) if result.refund else None,
    }


def _deposit_dict(deposit) -> dict:
    return {
        "id": str(deposit.id),
        "contract_id": str(deposit.contract_id),
        "company_name": deposit.company_name,
        "receivable_amount": deposit.receivable_amount,
        "received_amount": deposit.received_amount,
        "balance_cents": deposit.balance_cents,
        "status": deposit.status,
        "payer_name": deposit.payer_name,
    }


def _offset_dict(offset) -> dict:
    return {
        "id": str(offset.id),
        "deposit_id": str(offset.deposit_id),
        "installment_id": str(offset.installment_id),
        "amount": offset.amount,
        "method": offset.method,
        "status": offset.status,
        "confirmed_by": offset.confirmed_by,
    }


def _refund_dict(refund) -> dict:
    return {
        "id": str(refund.id),
        "deposit_id": str(refund.deposit_id),
        "amount": refund.amount,
        "payee_name": refund.payee_name,
        "status": refund.status,
        "executed_at": refund.executed_at.isoformat() if refund.executed_at else None,
        "executed_by": refund.executed_by,
        "voucher_attachment_key": refund.voucher_attachment_key,
    }
