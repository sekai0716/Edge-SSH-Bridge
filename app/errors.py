from __future__ import annotations


class BridgeError(Exception):
    def __init__(
        self,
        error_type: str,
        message: str,
        status_code: int,
        *,
        duration_ms: int = 0,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.status_code = status_code
        self.duration_ms = duration_ms

