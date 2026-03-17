from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .errors import BridgeError
from .host_keys import TofuHostKeyStore
from .models import ForwardErrorResponse, ForwardRequest
from .service import SSHBridgeService
from .session_manager import SessionManager
from .settings import Settings


def create_app(
    *,
    settings: Settings | None = None,
    session_manager: SessionManager | None = None,
    service: SSHBridgeService | None = None,
) -> FastAPI:
    effective_settings = settings or Settings.from_env()
    effective_session_manager = session_manager or SessionManager(
        host_key_store=TofuHostKeyStore(effective_settings.known_hosts_path),
        connect_timeout_seconds=effective_settings.connect_timeout_seconds,
    )
    effective_service = service or SSHBridgeService(
        session_manager=effective_session_manager,
        default_command_timeout_seconds=(
            effective_settings.default_command_timeout_seconds
        ),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = effective_settings
        app.state.session_manager = effective_session_manager
        app.state.service = effective_service

        cleanup_task = None
        if effective_settings.enable_cleanup_task:
            cleanup_task = asyncio.create_task(
                _cleanup_loop(
                    session_manager=effective_session_manager,
                    cleanup_interval_seconds=(
                        effective_settings.cleanup_interval_seconds
                    ),
                    session_idle_seconds=(
                        effective_settings.session_idle_seconds
                    ),
                )
            )
        try:
            yield
        finally:
            if cleanup_task is not None:
                cleanup_task.cancel()
                with suppress(asyncio.CancelledError):
                    await cleanup_task
            effective_session_manager.close_all()

    app = FastAPI(lifespan=lifespan)
    app.add_exception_handler(BridgeError, _bridge_error_handler)
    app.add_exception_handler(
        RequestValidationError,
        _request_validation_handler,
    )

    @app.get("/api/forward")
    def forward_get(
        request: Request,
        server: str = Query(..., min_length=1),
        port: int = Query(22, ge=1, le=65535),
        id: str = Query(..., min_length=1),
        password: str = Query(..., min_length=1),
        command: str = Query(..., min_length=1),
        timeout_seconds: int | None = Query(None, ge=1),
    ) -> dict[str, object]:
        payload = ForwardRequest(
            server=server,
            port=port,
            id=id,
            password=password,
            command=command,
            timeout_seconds=timeout_seconds,
        )
        return request.app.state.service.forward(payload)

    @app.post("/api/forward")
    def forward_post(
        payload: ForwardRequest,
        request: Request,
    ) -> dict[str, object]:
        return request.app.state.service.forward(payload)

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    return app


async def _cleanup_loop(
    *,
    session_manager: SessionManager,
    cleanup_interval_seconds: int,
    session_idle_seconds: int,
) -> None:
    while True:
        await asyncio.sleep(cleanup_interval_seconds)
        session_manager.cleanup_idle_sessions(session_idle_seconds)


def _bridge_error_handler(_: Request, exc: BridgeError) -> JSONResponse:
    body = ForwardErrorResponse(
        error_type=exc.error_type,
        error=exc.message,
        duration_ms=exc.duration_ms,
    )
    return JSONResponse(status_code=exc.status_code, content=body.model_dump())


def _request_validation_handler(
    _: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    message = "; ".join(
        " -> ".join(str(part) for part in error["loc"]) + f": {error['msg']}"
        for error in exc.errors()
    )
    body = ForwardErrorResponse(
        error_type="invalid_request",
        error=message or "Invalid request",
        duration_ms=0,
    )
    return JSONResponse(status_code=400, content=body.model_dump())
