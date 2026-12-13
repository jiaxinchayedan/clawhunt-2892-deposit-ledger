"""消费 deposit.received 事件（押金分期到账）——第二条事件入口。

与 deposit.release_requested 共用 event_dedup 表，按 event_id + handler 幂等：
同一事件重放不会重复建账。
"""

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.config import get_settings
from app.consumers.deposit_release_requested import parse_event
from app.models.deposit import HANDLER_DEPOSIT_RECEIVED, Deposit
from app.services import deposit_ledger


@dataclass(frozen=True)
class HandledEvent:
    skipped: bool
    deposit: Deposit | None = None


def handle_event(session: Session, event: dict) -> HandledEvent:
    payload = event.get("payload", event)
    event_id = payload["event_id"]
    if deposit_ledger.event_seen(session, event_id, HANDLER_DEPOSIT_RECEIVED):
        return HandledEvent(skipped=True)

    installment_id = payload.get("deposit_installment_id")
    site_id = payload.get("site_id")
    deposit = deposit_ledger.post_deposit(
        session,
        org_id=uuid.UUID(str(payload["org_id"])),
        site_id=uuid.UUID(str(site_id)) if site_id else None,
        contract_id=uuid.UUID(str(payload["contract_id"])),
        company_name=payload["company_name"],
        receivable_amount=int(payload["receivable_amount"]),
        received_amount=int(payload["received_amount"]),
        payer_name=payload["payer_name"],
        deposit_installment_id=uuid.UUID(str(installment_id)) if installment_id else None,
        created_by=payload.get("created_by", "system:deposit.received"),
        event_id=event_id,
        handler=HANDLER_DEPOSIT_RECEIVED,
        stream=get_settings().deposit_stream,
    )
    return HandledEvent(skipped=False, deposit=deposit)


__all__ = ["HandledEvent", "handle_event", "parse_event"]
