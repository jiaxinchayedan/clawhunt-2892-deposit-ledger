"""押金台账服务：建账、抵扣、财务确认、退还申请、两级审批、执行留痕。"""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.errors import (
    ApprovalIncomplete,
    DepositNotFound,
    DepositPayeeMismatch,
    InvalidApprovalLevel,
    InvalidDeposit,
    InvalidExecution,
    InvalidOffset,
    InvalidRefundAmount,
    OffsetNotConfirmed,
    OffsetNotFound,
    RefundNotFound,
    SameApproverBothLevels,
)
from app.models.deposit import (
    APPROVAL_APPROVED,
    APPROVAL_LEVELS,
    APPROVAL_PENDING,
    HANDLER_DEPOSIT_RECEIVED,
    HANDLER_RELEASE_REQUESTED,
    OFFSET_METHOD,
    Deposit,
    DepositStatus,
    EventDedup,
    ReleaseApproval,
    ReleaseRequest,
    ReleaseStatus,
    Writeoff,
    WriteoffStatus,
)
from app.stubs import finance


def event_seen(session: Session, event_id: str, handler: str) -> bool:
    """事件幂等：同一 event_id 在同一 handler 下只处理一次。"""
    return (
        session.scalar(
            select(EventDedup).where(
                EventDedup.event_id == event_id,
                EventDedup.handler == handler,
            )
        )
        is not None
    )


def _record_event(
    session: Session,
    *,
    event_id: str,
    handler: str,
    stream: str,
    org_id: uuid.UUID,
    site_id: uuid.UUID | None,
    created_by: str,
) -> EventDedup:
    row = EventDedup(
        org_id=org_id,
        site_id=site_id,
        event_id=event_id,
        handler=handler,
        stream=stream,
        created_by=created_by,
    )
    session.add(row)
    session.flush()
    return row


def _get_deposit(session: Session, deposit_id: uuid.UUID) -> Deposit:
    deposit = session.get(Deposit, deposit_id)
    if deposit is None or deposit.deleted_at is not None:
        raise DepositNotFound(str(deposit_id))
    return deposit


def get_deposit_for_read(session: Session, deposit_id: uuid.UUID) -> Deposit:
    """只读取用：接口层先拿台账做数据范围校验。"""
    return _get_deposit(session, deposit_id)


def _latest_deposit(session: Session, contract_id: uuid.UUID, org_id: uuid.UUID) -> Deposit | None:
    return session.scalar(
        select(Deposit)
        .where(
            Deposit.contract_id == contract_id,
            Deposit.org_id == org_id,
            Deposit.deleted_at.is_(None),
        )
        .order_by(Deposit.created_at.desc())
    )


def post_deposit(
    session: Session,
    *,
    org_id: uuid.UUID,
    contract_id: uuid.UUID,
    company_name: str,
    receivable_amount: int,
    received_amount: int,
    payer_name: str,
    created_by: str,
    site_id: uuid.UUID | None = None,
    deposit_installment_id: uuid.UUID | None = None,
    event_id: str | None = None,
    handler: str = HANDLER_DEPOSIT_RECEIVED,
    stream: str = "manual",
) -> Deposit:
    """押金分期到账后建账。同一押金分期重复调用时返回已有台账（幂等）；
    传入 event_id 时再按 event_id + handler 幂等。"""
    if event_id is not None and event_seen(session, event_id, handler):
        existing = _latest_deposit(session, contract_id, org_id)
        if existing is None:
            raise DepositNotFound(str(contract_id))
        return existing

    if receivable_amount < 0 or received_amount < 0:
        raise InvalidDeposit("金额不能为负")
    if received_amount > receivable_amount:
        raise InvalidDeposit("已收金额不能大于应收金额")
    if not payer_name.strip():
        raise InvalidDeposit("付款户名不能为空")

    if deposit_installment_id is not None:
        existing = session.scalar(
            select(Deposit).where(
                Deposit.deposit_installment_id == deposit_installment_id,
                Deposit.deleted_at.is_(None),
            )
        )
        if existing is not None:
            return existing
        item = finance.get_installment(session, deposit_installment_id)
        if item.fee_type != finance.FEE_TYPE_DEPOSIT:
            raise InvalidDeposit("只有 fee_type=deposit 的分期可以进入押金台账")
        finance.mark_received(session, item, received_amount)

    status = DepositStatus.PENDING if received_amount == 0 else DepositStatus.HELD
    deposit = Deposit(
        org_id=org_id,
        site_id=site_id,
        contract_id=contract_id,
        company_name=company_name,
        deposit_installment_id=deposit_installment_id,
        receivable_amount=receivable_amount,
        received_amount=received_amount,
        balance_cents=received_amount,
        status=status,
        payer_name=payer_name,
        created_by=created_by,
    )
    session.add(deposit)
    session.flush()

    if event_id is not None:
        _record_event(
            session,
            event_id=event_id,
            handler=handler,
            stream=stream,
            org_id=deposit.org_id,
            site_id=deposit.site_id,
            created_by=created_by,
        )
    return deposit


def _pending_offset_amount(session: Session, installment_id: uuid.UUID) -> int:
    """该分期上已发起、尚未确认的核销金额合计（占用未结清额）。"""
    amounts = session.scalars(
        select(Writeoff.amount).where(
            Writeoff.installment_id == installment_id,
            Writeoff.status == WriteoffStatus.PENDING_FINANCE,
            Writeoff.deleted_at.is_(None),
        )
    )
    return sum(amounts)


def apply_offset(
    session: Session,
    *,
    deposit_id: uuid.UUID,
    installment_id: uuid.UUID,
    amount: int,
    created_by: str,
    note: str | None = None,
) -> Writeoff:
    """生成 method=deposit_offset 的核销记录（writeoffs），状态 pending_finance，等财务确认。

    此处不改押金余额，也不改分期状态；两者都在 confirm_offset() 里生效。
    """
    deposit = _get_deposit(session, deposit_id)
    item = finance.get_installment(session, installment_id)
    if item.fee_type not in finance.REVENUE_FEE_TYPES:
        raise InvalidOffset("只能抵扣租金或服务费分期")
    if item.status != finance.STATUS_OVERDUE:
        raise InvalidOffset("只有未结清（overdue）的分期可以抵扣")
    if amount <= 0:
        raise InvalidOffset("抵扣金额必须大于 0")
    reserved = _pending_offset_amount(session, item.id)
    if amount > finance.outstanding_amount(item) - reserved:
        raise InvalidOffset("抵扣金额超过该分期未结清金额")
    if amount > deposit.balance_cents:
        raise InvalidOffset("抵扣金额超过押金余额")

    writeoff = Writeoff(
        org_id=deposit.org_id,
        site_id=deposit.site_id,
        deposit_id=deposit.id,
        installment_id=item.id,
        amount=amount,
        method=OFFSET_METHOD,
        status=WriteoffStatus.PENDING_FINANCE,
        note=note,
        created_by=created_by,
    )
    session.add(writeoff)
    session.flush()
    return writeoff


def confirm_offset(
    session: Session,
    *,
    deposit_id: uuid.UUID,
    offset_id: uuid.UUID,
    confirmed_by: str,
) -> Writeoff:
    """财务确认核销：分期置为 received，押金余额减去抵扣额。"""
    deposit = _get_deposit(session, deposit_id)
    writeoff = session.get(Writeoff, offset_id)
    if writeoff is None or writeoff.deleted_at is not None or writeoff.deposit_id != deposit.id:
        raise OffsetNotFound(str(offset_id))
    if writeoff.status == WriteoffStatus.CONFIRMED:
        return writeoff
    if writeoff.status != WriteoffStatus.PENDING_FINANCE:
        raise OffsetNotConfirmed(writeoff.status)
    if writeoff.amount > deposit.balance_cents:
        raise InvalidOffset("抵扣金额超过押金余额")

    item = finance.get_installment(session, writeoff.installment_id)
    if writeoff.amount > finance.outstanding_amount(item):
        raise InvalidOffset("抵扣金额超过该分期未结清金额")
    finance.mark_received(session, item, writeoff.amount)

    writeoff.status = WriteoffStatus.CONFIRMED
    writeoff.confirmed_by = confirmed_by
    writeoff.confirmed_at = clock.now()
    deposit.balance_cents = deposit.balance_cents - writeoff.amount
    deposit.updated_at = clock.now()
    session.add_all([writeoff, deposit])
    session.flush()
    return writeoff


def create_refund(
    session: Session,
    *,
    deposit_id: uuid.UUID,
    amount: int,
    payee_name: str,
    created_by: str,
    reason: str | None = None,
) -> ReleaseRequest:
    """退还申请（release_requests）。收款户名必须与原付款户名精确一致，否则不落库。"""
    deposit = _get_deposit(session, deposit_id)
    if payee_name != deposit.payer_name:
        raise DepositPayeeMismatch(f"payee_name={payee_name!r} 与原付款户名不一致")
    if amount <= 0:
        raise InvalidRefundAmount("退还金额必须大于 0")
    if amount > deposit.balance_cents:
        raise InvalidRefundAmount("退还金额超过押金余额")

    release_request = ReleaseRequest(
        org_id=deposit.org_id,
        site_id=deposit.site_id,
        deposit_id=deposit.id,
        amount=amount,
        payee_name=payee_name,
        status=ReleaseStatus.PENDING_APPROVAL,
        reason=reason,
        created_by=created_by,
    )
    session.add(release_request)
    session.flush()
    for level in APPROVAL_LEVELS:
        session.add(
            ReleaseApproval(
                org_id=deposit.org_id,
                site_id=deposit.site_id,
                release_request_id=release_request.id,
                approval_level=level,
                status=APPROVAL_PENDING,
                created_by=created_by,
            )
        )
    session.flush()
    return release_request


def _get_refund(session: Session, deposit: Deposit, refund_id: uuid.UUID) -> ReleaseRequest:
    release_request = session.get(ReleaseRequest, refund_id)
    if (
        release_request is None
        or release_request.deleted_at is not None
        or release_request.deposit_id != deposit.id
    ):
        raise RefundNotFound(str(refund_id))
    return release_request


def _approvals(session: Session, release_request: ReleaseRequest) -> list[ReleaseApproval]:
    return list(
        session.scalars(
            select(ReleaseApproval).where(
                ReleaseApproval.release_request_id == release_request.id,
                ReleaseApproval.deleted_at.is_(None),
            )
        )
    )


def approve_refund(
    session: Session,
    *,
    deposit_id: uuid.UUID,
    refund_id: uuid.UUID,
    approval_level: str,
    approved_by: str,
) -> ReleaseApproval:
    if approval_level not in APPROVAL_LEVELS:
        raise InvalidApprovalLevel(approval_level)
    deposit = _get_deposit(session, deposit_id)
    release_request = _get_refund(session, deposit, refund_id)
    if release_request.status == ReleaseStatus.EXECUTED:
        raise InvalidApprovalLevel("已执行的退还申请不能再审批")

    approvals = _approvals(session, release_request)
    approval = next((a for a in approvals if a.approval_level == approval_level), None)
    if approval is None:
        raise InvalidApprovalLevel(approval_level)

    # 同一个人不能兼两级审批
    for other in approvals:
        if (
            other.approval_level != approval_level
            and other.status == APPROVAL_APPROVED
            and other.approved_by == approved_by
        ):
            raise SameApproverBothLevels(f"{approved_by} 已审批另一级 {other.approval_level}")

    if approval.status != APPROVAL_APPROVED:
        approval.status = APPROVAL_APPROVED
        approval.approved_by = approved_by
        approval.approved_at = clock.now()
        session.add(approval)

    if approvals and all(a.status == APPROVAL_APPROVED for a in approvals):
        release_request.status = ReleaseStatus.APPROVED
        release_request.updated_at = clock.now()
        session.add(release_request)
    session.flush()
    return approval


def execute_refund(
    session: Session,
    *,
    deposit_id: uuid.UUID,
    refund_id: uuid.UUID,
    executed_by: str,
    voucher_attachment_key: str,
    executed_at=None,
) -> ReleaseRequest:
    """退款在系统外通过银行转账完成，这里只记录执行日期、执行人与凭证附件。

    两级审批（finance + site_manager）缺任一级即拒绝；两级必须由不同的人审批。
    """
    deposit = _get_deposit(session, deposit_id)
    release_request = _get_refund(session, deposit, refund_id)
    if release_request.status == ReleaseStatus.EXECUTED:
        return release_request
    if not voucher_attachment_key.strip():
        raise InvalidExecution("必须提供凭证附件")

    approvals = _approvals(session, release_request)
    approved = [a for a in approvals if a.status == APPROVAL_APPROVED]
    approved_levels = {a.approval_level for a in approved}
    missing = [level for level in APPROVAL_LEVELS if level not in approved_levels]
    if missing:
        raise ApprovalIncomplete(f"缺少审批：{missing}")
    if len({a.approved_by for a in approved}) < len(APPROVAL_LEVELS):
        raise SameApproverBothLevels("两级审批必须由不同的人完成")
    if release_request.amount > deposit.balance_cents:
        raise InvalidRefundAmount("退还金额超过押金余额")

    release_request.status = ReleaseStatus.EXECUTED
    release_request.executed_at = executed_at or clock.now()
    release_request.executed_by = executed_by
    release_request.voucher_attachment_key = voucher_attachment_key
    release_request.updated_at = clock.now()

    deposit.balance_cents = deposit.balance_cents - release_request.amount
    deposit.status = (
        DepositStatus.RELEASED
        if deposit.balance_cents == 0
        else DepositStatus.PARTIALLY_RELEASED
    )
    deposit.updated_at = clock.now()
    session.add_all([release_request, deposit])
    session.flush()
    return release_request


@dataclass
class ReleaseResult:
    deposit: Deposit
    offsets: list[Writeoff] = field(default_factory=list)
    refund: ReleaseRequest | None = None
    skipped: bool = False


def request_release(
    session: Session,
    *,
    contract_id: uuid.UUID,
    org_id: uuid.UUID,
    requested_by: str,
    site_id: uuid.UUID | None = None,
    event_id: str | None = None,
    handler: str = HANDLER_RELEASE_REQUESTED,
    stream: str = "manual",
) -> ReleaseResult:
    """退租或到期不续约：先用押金抵扣未结清的租金/服务费（待财务确认），
    剩余部分生成退还申请（待两级审批）。事件与手工发起共用这段逻辑。"""
    if event_id is not None and event_seen(session, event_id, handler):
        return ReleaseResult(
            deposit=_latest_deposit(session, contract_id, org_id), skipped=True
        )

    deposit = _latest_deposit(session, contract_id, org_id)
    if deposit is None:
        raise DepositNotFound(str(contract_id))

    planned = 0
    writeoffs: list[Writeoff] = []
    for item in finance.list_unsettled_installments(session, contract_id):
        remaining = deposit.balance_cents - planned
        amount = min(finance.outstanding_amount(item), remaining)
        if amount <= 0:
            break
        writeoffs.append(
            apply_offset(
                session,
                deposit_id=deposit.id,
                installment_id=item.id,
                amount=amount,
                created_by=requested_by,
                note="退租/到期不续约自动发起",
            )
        )
        planned += amount

    remaining = deposit.balance_cents - planned
    refund = None
    if remaining > 0:
        refund = create_refund(
            session,
            deposit_id=deposit.id,
            amount=remaining,
            payee_name=deposit.payer_name,
            created_by=requested_by,
            reason="退租/到期不续约",
        )

    if event_id is not None:
        _record_event(
            session,
            event_id=event_id,
            handler=handler,
            stream=stream,
            org_id=deposit.org_id,
            site_id=deposit.site_id,
            created_by=requested_by,
        )
    return ReleaseResult(deposit=deposit, offsets=writeoffs, refund=refund)
