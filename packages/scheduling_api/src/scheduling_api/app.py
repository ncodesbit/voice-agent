from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from scheduling_api import __version__
from scheduling_api.clock import Clock, system_clock
from scheduling_api.config import Settings
from scheduling_api.db import Base, create_engine, create_sessionmaker
from scheduling_api.errors import DomainError
from scheduling_api.observability import RequestContextMiddleware, request_id_var
from scheduling_api.routes import router
from scheduling_api.schemas import ErrorBody, ErrorResponse, Health
from scheduling_api.seed import seed_if_empty
from scheduling_api.service import BookingService, ClinicPolicy

logger = logging.getLogger(__name__)

_DESCRIPTION = """
Scheduling backend for **Maple Street Dental**, a fictional clinic used to demonstrate
a voice AI receptionist. Appointment times are returned with the clinic's UTC offset;
audit timestamps (`created_at`, ...) are UTC. Errors share one envelope:
`{"error": {"code", "message", "request_id", "details"}}`.
"""


def create_app(settings: Settings | None = None, *, clock: Clock = system_clock) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings.database_url)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessionmaker = create_sessionmaker(engine)
        if settings.seed_demo_data:
            async with sessionmaker() as session, session.begin():
                if await seed_if_empty(session):
                    logger.info("seeded demo clinic data")
        app.state.engine = engine
        app.state.booking_service = BookingService(
            sessionmaker, ClinicPolicy.from_settings(settings), clock
        )
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="Maple Street Dental Scheduling API (fictional)",
        version=__version__,
        description=_DESCRIPTION,
        lifespan=lifespan,
    )
    app.add_middleware(RequestContextMiddleware)
    _install_error_handlers(app)
    app.include_router(router)

    @app.get("/healthz", response_model=Health, tags=["ops"])
    async def healthz(request: Request) -> Health:
        async with request.app.state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return Health(status="ok")

    return app


def _error(
    status_code: int, code: str, message: str, details: list[dict[str, Any]] | None = None
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorBody(
            code=code, message=message, request_id=request_id_var.get(), details=details
        )
    )
    return JSONResponse(status_code=status_code, content=body.model_dump(exclude_none=True))


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain(_: Request, exc: DomainError) -> JSONResponse:
        return _error(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Deliberately omit the offending input: it may contain a caller's phone number.
        details = [
            {"loc": list(err["loc"]), "message": err["msg"], "type": err["type"]}
            for err in exc.errors()
        ]
        return _error(422, "validation_error", "The request is invalid.", details)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return _error(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error", exc_info=exc)
        return _error(500, "internal_error", "Something went wrong on our side.")
