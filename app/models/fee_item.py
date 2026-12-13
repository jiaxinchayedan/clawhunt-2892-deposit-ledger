"""分期/应收项 fee_items。

本单用它承接 S4-FIN-001 的分期数据（接口桩 app/stubs/finance.py 读写这张表）。
真实接入 S4-FIN-001 后，本表的迁移应改为指向对方已有的表，详见 README「对接点」。
金额单位：分。
"""

import uuid
from datetime import date

from sqlalchemy import CheckConstraint, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BusinessTableMixin


class FeeItem(Base, BusinessTableMixin):
    __tablename__ = "fee_items"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_fee_items_amount_non_negative"),
        CheckConstraint("received_amount >= 0", name="ck_fee_items_received_non_negative"),
    )

    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    company_name: Mapped[str] = mapped_column(String(200), nullable=False)
    fee_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    received_amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    due_date: Mapped[date | None] = mapped_column(nullable=True)
