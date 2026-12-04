from collections.abc import Callable, Coroutine
from typing import Annotated, Literal

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, SecretStr, field_validator

from imga_api.services.trendyol_connector import TrendyolCredentials, TrendyolError

FetchKinds = Annotated[list[Literal["questions", "claims"]], Field(min_length=1, max_length=2)]


def default_kinds() -> FetchKinds:
    return ["questions", "claims"]


class CredentialsInput(BaseModel):
    seller_id: str = Field(pattern=r"^[0-9]+$", max_length=32)
    api_key: SecretStr
    api_secret: SecretStr

    @field_validator("api_key", "api_secret")
    @classmethod
    def validate_secret(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip() or len(value) > 4096:
            raise ValueError("invalid credential")
        return value

    def credentials(self) -> TrendyolCredentials:
        return TrendyolCredentials(self.seller_id, self.api_key, self.api_secret)


class FetchedCounts(BaseModel):
    questions: int = 0
    claims: int = 0


class ErrorBody(BaseModel):
    code: str


class RouteError(Exception):
    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


class TrendyolRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def safe_handler(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                # FastAPI includes the original input (sometimes the complete credential body).
                return JSONResponse({"code": "invalid_request"}, status_code=422)
            except TrendyolError as exc:
                return JSONResponse({"code": exc.code}, status_code=422)
            except RouteError as exc:
                return JSONResponse({"code": exc.code}, status_code=exc.status_code)

        return safe_handler
