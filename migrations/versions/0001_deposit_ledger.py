"""deposit ledger

Revision ID: 0001_deposit_ledger
Revises: None
Create Date: 2026-12-13

表：deposits / writeoffs / release_requests / fee_items（四张业务表）
    + release_approvals / event_dedup（两张辅助表）。
按 PostgreSQL 16 编写，已在 PostgreSQL 16（容器 clawhunt-pg16）上实跑：
upgrade head / downgrade -1 / upgrade head / alembic check 四条命令退出码均为 0，
日志见 evidence-server/2892_pg_evidence_v2.log。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001_deposit_ledger"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _audit_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "fee_items",
        *_audit_columns(),
        sa.Column("contract_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("company_name", sa.String(length=200), nullable=False),
        sa.Column("fee_type", sa.String(length=32), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("received_amount", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.CheckConstraint("amount >= 0", name="ck_fee_items_amount_non_negative"),
        sa.CheckConstraint("received_amount >= 0", name="ck_fee_items_received_non_negative"),
    )
    op.create_index("ix_fee_items_org_id", "fee_items", ["org_id"])
    op.create_index("ix_fee_items_site_id", "fee_items", ["site_id"])
    op.create_index("ix_fee_items_contract_id", "fee_items", ["contract_id"])

    op.create_table(
        "deposits",
        *_audit_columns(),
        sa.Column("contract_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("company_name", sa.String(length=200), nullable=False),
        sa.Column("deposit_installment_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("receivable_amount", sa.Integer(), nullable=False),
        sa.Column("received_amount", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("balance_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("payer_name", sa.String(length=200), nullable=False),
        sa.CheckConstraint("receivable_amount >= 0", name="ck_deposits_receivable_non_negative"),
        sa.CheckConstraint("received_amount >= 0", name="ck_deposits_received_non_negative"),
        sa.CheckConstraint("balance_cents >= 0", name="ck_deposits_balance_cents_non_negative"),
        sa.CheckConstraint(
            "status IN ('pending','held','partially_released','released')",
            name="ck_deposits_status",
        ),
        sa.UniqueConstraint("deposit_installment_id", name="uq_deposits_installment"),
    )
    op.create_index("ix_deposits_org_id", "deposits", ["org_id"])
    op.create_index("ix_deposits_site_id", "deposits", ["site_id"])
    op.create_index("ix_deposits_contract_id", "deposits", ["contract_id"])

    op.create_table(
        "writeoffs",
        *_audit_columns(),
        sa.Column(
            "deposit_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("deposits.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("installment_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False, server_default="deposit_offset"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending_finance"),
        sa.Column("confirmed_by", sa.String(length=64), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.CheckConstraint("amount > 0", name="ck_writeoffs_amount_positive"),
        sa.CheckConstraint("method = 'deposit_offset'", name="ck_writeoffs_method"),
        sa.CheckConstraint("status IN ('pending_finance','confirmed')", name="ck_writeoffs_status"),
    )
    op.create_index("ix_writeoffs_org_id", "writeoffs", ["org_id"])
    op.create_index("ix_writeoffs_site_id", "writeoffs", ["site_id"])
    op.create_index("ix_writeoffs_deposit_id", "writeoffs", ["deposit_id"])
    op.create_index("ix_writeoffs_installment_id", "writeoffs", ["installment_id"])

    op.create_table(
        "release_requests",
        *_audit_columns(),
        sa.Column(
            "deposit_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("deposits.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("payee_name", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending_approval"),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_by", sa.String(length=64), nullable=True),
        sa.Column("voucher_attachment_key", sa.String(length=500), nullable=True),
        sa.CheckConstraint("amount > 0", name="ck_release_requests_amount_positive"),
        sa.CheckConstraint(
            "status IN ('pending_approval','approved','executed')",
            name="ck_release_requests_status",
        ),
    )
    op.create_index("ix_release_requests_org_id", "release_requests", ["org_id"])
    op.create_index("ix_release_requests_site_id", "release_requests", ["site_id"])
    op.create_index("ix_release_requests_deposit_id", "release_requests", ["deposit_id"])

    op.create_table(
        "release_approvals",
        *_audit_columns(),
        sa.Column(
            "release_request_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("release_requests.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("approval_level", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("approved_by", sa.String(length=64), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("release_request_id", "approval_level", name="uq_release_approval_level"),
        sa.CheckConstraint(
            "approval_level IN ('finance','site_manager')", name="ck_release_approvals_level"
        ),
        sa.CheckConstraint("status IN ('pending','approved')", name="ck_release_approvals_status"),
    )
    op.create_index("ix_release_approvals_org_id", "release_approvals", ["org_id"])
    op.create_index("ix_release_approvals_site_id", "release_approvals", ["site_id"])
    op.create_index(
        "ix_release_approvals_release_request_id", "release_approvals", ["release_request_id"]
    )

    op.create_table(
        "event_dedup",
        *_audit_columns(),
        sa.Column("event_id", sa.String(length=128), nullable=False),
        sa.Column("handler", sa.String(length=64), nullable=False),
        sa.Column("stream", sa.String(length=128), nullable=False),
        sa.UniqueConstraint("event_id", "handler", name="uq_event_dedup_event_handler"),
    )
    op.create_index("ix_event_dedup_org_id", "event_dedup", ["org_id"])
    op.create_index("ix_event_dedup_site_id", "event_dedup", ["site_id"])


def downgrade() -> None:
    op.drop_table("event_dedup")
    op.drop_table("release_approvals")
    op.drop_table("release_requests")
    op.drop_table("writeoffs")
    op.drop_table("deposits")
    op.drop_table("fee_items")
