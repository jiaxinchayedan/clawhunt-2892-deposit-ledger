"""领域异常。服务层只抛这些，不抛 HTTPException；由 API 层映射为状态码。"""


class DomainError(Exception):
    code = "domain_error"
    http_status = 400

    def __init__(self, message: str = ""):
        super().__init__(message or self.code)


class AuthenticationRequired(DomainError):
    code = "authentication_required"
    http_status = 401


class PermissionDenied(DomainError):
    code = "permission_denied"
    http_status = 403


class DepositNotFound(DomainError):
    code = "deposit_not_found"
    http_status = 404


class InstallmentNotFound(DomainError):
    code = "installment_not_found"
    http_status = 404


class OffsetNotFound(DomainError):
    code = "offset_not_found"
    http_status = 404


class RefundNotFound(DomainError):
    code = "refund_not_found"
    http_status = 404


class InvalidDeposit(DomainError):
    code = "invalid_deposit"
    http_status = 422


class InvalidOffset(DomainError):
    code = "invalid_offset"
    http_status = 422


class OffsetNotConfirmed(DomainError):
    code = "offset_not_confirmed"
    http_status = 409


class DepositPayeeMismatch(DomainError):
    code = "payee_name_mismatch"
    http_status = 422


class InvalidRefundAmount(DomainError):
    code = "invalid_refund_amount"
    http_status = 422


class InvalidApprovalLevel(DomainError):
    code = "invalid_approval_level"
    http_status = 422


class ApprovalIncomplete(DomainError):
    code = "approval_incomplete"
    http_status = 409


class SameApproverBothLevels(DomainError):
    """同一个人不能兼两级审批。"""

    code = "same_approver_both_levels"
    http_status = 409


class InvalidExecution(DomainError):
    code = "invalid_execution"
    http_status = 422
