"""押金台账业务表：deposits / writeoffs / release_requests，
辅助表：release_approvals / event_dedup。金额单位：分。

表名与合同摘要逐字一致；fee_items（分期/应收项）见 app/models/fee_item.py。
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BusinessTableMixin


class DepositStatus:
    PENDING = "pending"
    HELD = "held"
    PARTIALLY_RELEASED = "partially_released"
    RELEASED = "released"

    ALL = (PENDING, HELD, PARTIALLY_RELEASED, RELEASED)


class WriteoffStatus:
    PENDING_FINANCE = "pending_finance"
    CONFIRMED = "confirmed"

    ALL = (PENDING_FINANCE, CONFIRMED)


class ReleaseStatus:
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    EXECUTED = "executed"

    ALL = (PENDING_APPROVAL, APPROVED, EXECUTED)


APPROVAL_LEVELS = ("finance", "site_manager")
APPROVAL_PENDING = "pending"
APPROVAL_APPROVED = "approved"

OFFSET_METHOD = "deposit_offset"

# 事件幂等的 handler 取值：两条事件入口各一个
HANDLER_DEPOSIT_RECEIVED = "deposit_received"
HANDLER_RELEASE_REQUESTED = "release_requested"


class Deposit(Base, BusinessTableMixin):
    """押金台账：合同、企业、应收、已收、余额、状态。"""

    __tablename__ = "deposits"
    __table_args__ = (
        CheckConstraint("receivable_amount >= 0", name="ck_deposits_receivable_non_negative"),
        CheckConstraint("received_amount >= 0", name="ck_deposits_received_non_negative"),
        CheckConstraint("balance_cents >= 0", name="ck_deposits_balance_cents_non_negative"),
        CheckConstraint(
            "status IN ('pending','held','partially_released','released')", name="ck_deposits_status"
        ),
        UniqueConstraint("deposit_installment_id", name="uq_deposits_installment"),
    )

    contract_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    company_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # 指向 fee_items 中 fee_type='deposit' 的那一行；不建外键（该表归 S4-FIN-001）
    deposit_installment_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    receivable_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    received_amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    balance_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=DepositStatus.PENDING)
    payer_name: Mapped[str] = mapped_column(String(200), nullable=False)


class Writeoff(Base, BusinessTableMixin):
    """抵扣核销记录：method=deposit_offset，需财务确认。"""

    __tablename__ = "writeoffs"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_writeoffs_amount_positive"),
        CheckConstraint("method = 'deposit_offset'", name="ck_writeoffs_method"),
        CheckConstraint("status IN ('pending_finance','confirmed')", name="ck_writeoffs_status"),
    )

    deposit_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("deposits.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    installment_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False, default=OFFSET_METHOD)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=WriteoffStatus.PENDING_FINANCE)
    confirmed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)


class ReleaseRequest(Base, BusinessTableMixin):
    """退还申请：金额（分）、收款户名须与原付款户名一致。"""

    __tablename__ = "release_requests"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_release_requests_amount_positive"),
        CheckConstraint(
            "status IN ('pending_approval','approved','executed')",
            name="ck_release_requests_status",
        ),
    )

    deposit_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("deposits.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    payee_name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=ReleaseStatus.PENDING_APPROVAL)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    voucher_attachment_key: Mapped[str | None] = mapped_column(String(500), nullable=True)


class ReleaseApproval(Base, BusinessTableMixin):
    """两级审批：finance 与 site_manager 各一行。"""

    __tablename__ = "release_approvals"
    __table_args__ = (
        UniqueConstraint("release_request_id", "approval_level", name="uq_release_approval_level"),
        CheckConstraint(
            "approval_level IN ('finance','site_manager')", name="ck_release_approvals_level"
        ),
        CheckConstraint("status IN ('pending','approved')", name="ck_release_approvals_status"),
    )

    release_request_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("release_requests.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    approval_level: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=APPROVAL_PENDING)
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EventDedup(Base, BusinessTableMixin):
    """事件幂等表：event_id + handler 唯一，重放不重复建账、不重复生成核销与退还申请。"""

    __tablename__ = "event_dedup"
    __table_args__ = (
        UniqueConstraint("event_id", "handler", name="uq_event_dedup_event_handler"),
    )

    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    handler: Mapped[str] = mapped_column(String(64), nullable=False)
    stream: Mapped[str] = mapped_column(String(128), nullable=False)
