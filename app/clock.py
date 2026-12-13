"""时间来源。集中在一个模块里，便于测试用 monkeypatch 冻结时间。"""

from datetime import datetime, timezone


def now() -> datetime:
    return datetime.now(timezone.utc)
