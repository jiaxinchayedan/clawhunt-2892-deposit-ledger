"""S4-FIN-001 接口桩：分期/应收项（fee_items）查询与状态更新。

真实接入时本模块的函数改为调用 S4-FIN-001 的接口或直接读其表；
本单只使用 status、received_amount、fee_type 三个字段，金额单位为分。
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import InstallmentNotFound
from app.models.fee_item import FeeItem

FEE_TYPE_DEPOSIT = "deposit"
FEE_TYPE_RENT = "rent"
FEE_TYPE_SERVICE_FEE = "service_fee"
REVENUE_FEE_TYPES = (FEE_TYPE_RENT, FEE_TYPE_SERVICE_FEE)

STATUS_OVERDUE = "overdue"
STATUS_RECEIVED = "received"


def get_installment(session: Session, installment_id: uuid.UUID) -> FeeItem:
    item = session.get(FeeItem, installment_id)
    if item is None or item.deleted_at is not None:
        raise InstallmentNotFound(str(installment_id))
    return item


def list_contract_installments(session: Session, contract_id: uuid.UUID) -> list[FeeItem]:
    stmt = (
        select(FeeItem)
        .where(
            FeeItem.contract_id == contract_id,
            FeeItem.deleted_at.is_(None),
        )
        .order_by(FeeItem.due_date, FeeItem.id)
    )
    return list(session.scalars(stmt))


def list_unsettled_installments(session: Session, contract_id: uuid.UUID) -> list[FeeItem]:
    """未结清口径：fee_type 为租金/服务费且 status='overdue'。"""
    return [
        item
        for item in list_contract_installments(session, contract_id)
        if item.fee_type in REVENUE_FEE_TYPES and item.status == STATUS_OVERDUE
    ]


def outstanding_amount(item: FeeItem) -> int:
    return max(item.amount - item.received_amount, 0)


def mark_received(session: Session, item: FeeItem, amount: int) -> FeeItem:
    item.received_amount = item.received_amount + amount
    if item.received_amount >= item.amount:
        item.status = STATUS_RECEIVED
    session.add(item)
    return item
