"""消费 deposit.release_requested 事件（Redis Stream）。

handle_event() 是纯函数式的处理入口（只依赖 Session），便于在无 Redis 的环境里测试；
DepositReleaseConsumer 负责 Redis 读写与 ACK。
"""

import json
import uuid
from typing import Callable

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.deposit import HANDLER_RELEASE_REQUESTED
from app.services import deposit_ledger


def parse_event(fields: dict) -> dict:
    """把 Redis Stream 的字段（可能为 bytes）解析为事件字典。"""
    out: dict = {}
    for key, value in fields.items():
        k = key.decode() if isinstance(key, bytes) else key
        v = value.decode() if isinstance(value, bytes) else value
        out[k] = v
    if "payload" in out and isinstance(out["payload"], str):
        out["payload"] = json.loads(out["payload"])
    return out


def handle_event(session: Session, event: dict) -> deposit_ledger.ReleaseResult:
    """按 event_id + handler 幂等：同一事件重放不会重复建账、不会重复生成核销与退还申请。"""
    payload = event.get("payload", event)
    event_id = payload["event_id"]
    contract_id = uuid.UUID(str(payload["contract_id"]))
    org_id = uuid.UUID(str(payload["org_id"]))
    site_id = payload.get("site_id")
    return deposit_ledger.request_release(
        session,
        contract_id=contract_id,
        org_id=org_id,
        site_id=uuid.UUID(str(site_id)) if site_id else None,
        requested_by=payload.get("requested_by", "system:deposit.release_requested"),
        event_id=event_id,
        handler=HANDLER_RELEASE_REQUESTED,
        stream=get_settings().deposit_stream,
    )


class DepositReleaseConsumer:
    def __init__(self, redis_client, session_factory: Callable[[], Session]):
        self.redis = redis_client
        self.session_factory = session_factory
        settings = get_settings()
        self.stream = settings.deposit_stream
        self.group = settings.deposit_group
        self.consumer = settings.deposit_consumer

    def ensure_group(self) -> None:
        try:
            self.redis.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except Exception as exc:  # 组已存在时 Redis 返回 BUSYGROUP
            if "BUSYGROUP" not in str(exc):
                raise

    def run_once(self, count: int = 10, block_ms: int = 1000) -> int:
        self.ensure_group()
        messages = self.redis.xreadgroup(
            self.group, self.consumer, {self.stream: ">"}, count=count, block=block_ms
        )
        handled = 0
        for _stream, entries in messages:
            for message_id, fields in entries:
                session = self.session_factory()
                try:
                    handle_event(session, parse_event(fields))
                    session.commit()
                    self.redis.xack(self.stream, self.group, message_id)
                    handled += 1
                except Exception:
                    session.rollback()
                    raise
                finally:
                    session.close()
        return handled

    def run_forever(self) -> None:  # pragma: no cover - 需要真实 Redis
        while True:
            self.run_once()
