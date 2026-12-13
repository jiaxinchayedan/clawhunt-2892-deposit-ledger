"""S2-IAM 接口桩：身份、角色与数据范围。

桩模式下从请求头读取身份（X-User-Id / X-Role / X-Org-Id / X-Site-Id）。
真实接入时把 get_principal() 换成对 IAM_BASE_URL 的调用，IAM_TOKEN 作为凭据；
其余代码只依赖 Principal 与 require_role()。
"""

import uuid
from dataclasses import dataclass

from app.errors import AuthenticationRequired, PermissionDenied

ROLE_FINANCE = "finance"
ROLE_SITE_MANAGER = "site_manager"
KNOWN_ROLES = (ROLE_FINANCE, ROLE_SITE_MANAGER)


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: str
    org_id: uuid.UUID
    site_id: uuid.UUID | None = None


def get_principal(headers) -> Principal:
    user_id = headers.get("X-User-Id")
    role = headers.get("X-Role")
    org_id = headers.get("X-Org-Id")
    if not user_id or not role or not org_id:
        raise AuthenticationRequired("缺少身份请求头 X-User-Id / X-Role / X-Org-Id")
    site_id = headers.get("X-Site-Id")
    return Principal(
        user_id=user_id,
        role=role,
        org_id=uuid.UUID(org_id),
        site_id=uuid.UUID(site_id) if site_id else None,
    )


def require_role(principal: Principal, *roles: str) -> None:
    if principal.role not in roles:
        raise PermissionDenied(f"需要角色 {roles}" )


def in_scope(principal: Principal, *, org_id: uuid.UUID, site_id: uuid.UUID | None) -> bool:
    """数据范围：org 必须一致；principal 带 site_id 时，site 也必须一致。"""
    if org_id != principal.org_id:
        return False
    if principal.site_id is not None and site_id is not None and site_id != principal.site_id:
        return False
    return True
