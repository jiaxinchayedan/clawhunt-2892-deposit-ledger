"""FastAPI 应用。领域异常统一映射为 status_code + detail（detail 为领域错误码）。"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.deposits import router as deposits_router
from app.api.finance import router as finance_router
from app.errors import DomainError

app = FastAPI(title="押金台账", version="0.1.0")
app.include_router(deposits_router)
app.include_router(finance_router)


@app.exception_handler(DomainError)
async def domain_error_handler(_request: Request, exc: DomainError):
    return JSONResponse(status_code=exc.http_status, content={"detail": exc.code})


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
