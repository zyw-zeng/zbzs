import re
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.status_code = status
        self.code = code
        self.message = message
        self.details = details or {}


def success(request: Request, data, status: int = 200,
            headers: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"data": jsonable_encoder(data), "request_id": request.state.request_id},
        headers=headers,
    )


def register_contracts(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_id(request: Request, call_next):
        value = request.headers.get("x-request-id", "")
        request.state.request_id = value if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value) else uuid4().hex
        response = await call_next(request)
        response.headers["x-request-id"] = request.state.request_id
        return response

    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, error: ApiError):
        headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else {}
        return JSONResponse(
            status_code=error.status,
            content={"error": {"code": error.code, "message": error.message, "details": error.details},
                     "request_id": request.state.request_id},
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, error: RequestValidationError):
        fields = [{"field": ".".join(map(str, item["loc"])), "type": item["type"]}
                  for item in error.errors()]
        return await handle_api_error(request, ApiError(422, "invalid_request", "请求参数不符合要求", {"fields": fields}))

    @app.exception_handler(StarletteHTTPException)
    async def handle_http(request: Request, error: StarletteHTTPException):
        message = "接口或资源不存在" if error.status_code == 404 else "请求无法完成"
        return await handle_api_error(request, ApiError(error.status_code, "http_error", message))
