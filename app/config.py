"""配置与密钥只从环境变量读取，不提供代码内默认值（密钥类）。"""

import os
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    iam_base_url: str
    iam_token: str
    deposit_stream: str
    deposit_group: str
    deposit_consumer: str


def load_settings() -> Settings:
    return Settings(
        database_url=os.environ.get("DATABASE_URL", ""),
        redis_url=os.environ.get("REDIS_URL", ""),
        iam_base_url=os.environ.get("IAM_BASE_URL", ""),
        iam_token=os.environ.get("IAM_TOKEN", ""),
        deposit_stream=os.environ.get("DEPOSIT_STREAM", "deposit.release_requested"),
        deposit_group=os.environ.get("DEPOSIT_GROUP", "deposit-ledger"),
        deposit_consumer=os.environ.get("DEPOSIT_CONSUMER", "deposit-ledger-1"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
