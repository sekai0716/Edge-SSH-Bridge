from __future__ import annotations

import socket
import time
from typing import Callable

import paramiko

from .errors import BridgeError
from .models import ForwardRequest, ForwardSuccessResponse
from .session_manager import SessionManager, SessionEntry, StaleSessionError


class SSHBridgeService:
    def __init__(
        self,
        *,
        session_manager: SessionManager,
        default_command_timeout_seconds: int,
        time_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._session_manager = session_manager
        self._default_command_timeout_seconds = default_command_timeout_seconds
        self._time_fn = time_fn
        self._sleep_fn = sleep_fn

    def forward(self, request: ForwardRequest) -> dict[str, object]:
        start_time = self._time_fn()
        command_timeout = (
            request.timeout_seconds or self._default_command_timeout_seconds
        )

        for _ in range(2):
            session_key, entry, reused = self._get_session_or_raise(
                request, start_time
            )
            try:
                with self._session_manager.use_session(session_key, entry):
                    stdout, stderr, exit_code = self._execute_command(
                        entry=entry,
                        command=request.command,
                        timeout_seconds=command_timeout,
                    )
            except StaleSessionError:
                continue
            except socket.timeout as exc:
                self._session_manager.invalidate(session_key, entry)
                raise BridgeError(
                    "command_timeout",
                    "SSH command timed out",
                    504,
                    duration_ms=self._duration_ms(start_time),
                ) from exc
            except (paramiko.SSHException, EOFError, OSError) as exc:
                self._session_manager.invalidate(session_key, entry)
                continue

            response = ForwardSuccessResponse(
                stdout=stdout,
                stderr=stderr,
                exit_code=exit_code,
                session_reused=reused,
                duration_ms=self._duration_ms(start_time),
            )
            return response.model_dump()

        raise BridgeError(
            "execution_failed",
            "SSH command execution failed",
            502,
            duration_ms=self._duration_ms(start_time),
        )

    def _get_session_or_raise(
        self,
        request: ForwardRequest,
        start_time: float,
    ) -> tuple[str, SessionEntry, bool]:
        try:
            return self._session_manager.get_live_session(request)
        except paramiko.BadHostKeyException as exc:
            raise BridgeError(
                "host_key_mismatch",
                "SSH host key mismatch",
                409,
                duration_ms=self._duration_ms(start_time),
            ) from exc
        except paramiko.AuthenticationException as exc:
            raise BridgeError(
                "auth_failed",
                "SSH authentication failed",
                502,
                duration_ms=self._duration_ms(start_time),
            ) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise BridgeError(
                "connection_failed",
                "SSH connection timed out",
                502,
                duration_ms=self._duration_ms(start_time),
            ) from exc
        except (paramiko.SSHException, OSError) as exc:
            raise BridgeError(
                "connection_failed",
                "SSH connection failed",
                502,
                duration_ms=self._duration_ms(start_time),
            ) from exc

    def _execute_command(
        self,
        *,
        entry: SessionEntry,
        command: str,
        timeout_seconds: int,
    ) -> tuple[str, str, int]:
        stdin, stdout, stderr = entry.client.exec_command(
            command,
            timeout=timeout_seconds,
        )
        channel = stdout.channel
        stdout_chunks: list[bytes] = []
        stderr_chunks: list[bytes] = []
        deadline = self._time_fn() + timeout_seconds

        try:
            while True:
                read_any = False
                while channel.recv_ready():
                    stdout_chunks.append(channel.recv(65535))
                    read_any = True
                while channel.recv_stderr_ready():
                    stderr_chunks.append(channel.recv_stderr(65535))
                    read_any = True

                command_finished = (
                    channel.exit_status_ready()
                    and not channel.recv_ready()
                    and not channel.recv_stderr_ready()
                )
                if command_finished:
                    break

                if self._time_fn() >= deadline:
                    channel.close()
                    raise socket.timeout("SSH command timed out")

                if not read_any:
                    self._sleep_fn(0.05)

            exit_code = channel.recv_exit_status()
            return (
                b"".join(stdout_chunks).decode("utf-8", errors="replace"),
                b"".join(stderr_chunks).decode("utf-8", errors="replace"),
                exit_code,
            )
        finally:
            for stream in (stdin, stdout, stderr):
                close = getattr(stream, "close", None)
                if callable(close):
                    close()

    def _duration_ms(self, start_time: float) -> int:
        return int((self._time_fn() - start_time) * 1000)
