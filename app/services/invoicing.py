"""开票可选分期与回款率。

统一口径（全文只此一处定义）：fee_type='deposit' 的分期一律排除在开票可选分期列表之外，
且不计入回款率的分子与分母；回款率分子分母只统计 fee_type IN ('rent','service_fee')。
"""

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.stubs import finance
from app.stubs.finance import FeeItem


def list_invoiceable_installments(session: Session, contract_id: uuid.UUID) -> list[FeeItem]:
    return [
        item
        for item in finance.list_contract_installments(session, contract_id)
        if item.fee_type != finance.FEE_TYPE_DEPOSIT
    ]


@dataclass(frozen=True)
class CollectionRate:
    numerator: int
    denominator: int

    @property
    def rate(self) -> float | None:
        if self.denominator == 0:
            return None
        return self.numerator / self.denominator


def collection_rate(session: Session, contract_id: uuid.UUID) -> CollectionRate:
    items = [
        item
        for item in finance.list_contract_installments(session, contract_id)
        if item.fee_type in finance.REVENUE_FEE_TYPES
    ]
    numerator = sum(item.received_amount for item in items)
    denominator = sum(item.amount for item in items)
    return CollectionRate(numerator=numerator, denominator=denominator)
