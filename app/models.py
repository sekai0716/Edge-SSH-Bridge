from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ForwardRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server: str = Field(..., min_length=1)
    port: int = Field(22, ge=1, le=65535)
    id: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)
    command: str = Field(..., min_length=1)
    timeout_seconds: int | None = Field(None, ge=1)


class ForwardSuccessResponse(BaseModel):
    ok: Literal[True] = True
    stdout: str
    stderr: str
    exit_code: int
    session_reused: bool
    duration_ms: int


class ForwardErrorResponse(BaseModel):
    ok: Literal[False] = False
    error_type: str
    error: str
    duration_ms: int

