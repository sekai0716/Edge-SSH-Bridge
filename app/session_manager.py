from __future__ import annotations

import hashlib
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Iterator, Protocol

import paramiko

from .models import ForwardRequest


class HostKeyStore(Protocol):
    def load_into(self, client: paramiko.SSHClient) -> None: ...

    def create_policy(self) -> paramiko.MissingHostKeyPolicy: ...


class StaleSessionError(RuntimeError):
    """Raised when a caller holds a session entry that is no longer current."""


@dataclass
class SessionEntry:
    client: paramiko.SSHClient
    created_at: float
    last_used_at: float
    in_use: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


class SessionManager:
    def __init__(
        self,
        *,
        host_key_store: HostKeyStore,
        connect_timeout_seconds: int,
        client_factory: Callable[[], paramiko.SSHClient] = paramiko.SSHClient,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._host_key_store = host_key_store
        self._connect_timeout_seconds = connect_timeout_seconds
        self._client_factory = client_factory
        self._time_fn = time_fn
        self._sessions: dict[str, SessionEntry] = {}
        self._connect_locks: dict[str, threading.Lock] = {}
        self._lock = threading.RLock()

    def get_live_session(
        self,
        request: ForwardRequest,
    ) -> tuple[str, SessionEntry, bool]:
        session_key = self._make_session_key(request)
        connect_lock = self._get_connect_lock(session_key)

        with connect_lock:
            stale_entry = None
            with self._lock:
                entry = self._sessions.get(session_key)
                if entry is not None and self._transport_is_alive(entry.client):
                    entry.last_used_at = self._time_fn()
                    return session_key, entry, True
                if entry is not None:
                    stale_entry = self._sessions.pop(session_key)

            if stale_entry is not None:
                self._close_client(stale_entry.client)

            client = self._connect(request)
            now = self._time_fn()
            new_entry = SessionEntry(
                client=client,
                created_at=now,
                last_used_at=now,
            )
            with self._lock:
                self._sessions[session_key] = new_entry
            return session_key, new_entry, False

    @contextmanager
    def use_session(
        self,
        session_key: str,
        entry: SessionEntry,
    ) -> Iterator[None]:
        entry.lock.acquire()
        try:
            with self._lock:
                if self._sessions.get(session_key) is not entry:
                    raise StaleSessionError("Session entry is no longer current")
                entry.in_use = True
                entry.last_used_at = self._time_fn()
            yield
        finally:
            with self._lock:
                entry.in_use = False
                entry.last_used_at = self._time_fn()
            entry.lock.release()

    def invalidate(self, session_key: str, entry: SessionEntry) -> None:
        should_close = False
        with self._lock:
            if self._sessions.get(session_key) is entry:
                self._sessions.pop(session_key, None)
                should_close = True
        if should_close:
            self._close_client(entry.client)

    def cleanup_idle_sessions(self, max_idle_seconds: int) -> int:
        expired: list[SessionEntry] = []
        now = self._time_fn()
        with self._lock:
            for session_key, entry in list(self._sessions.items()):
                if entry.in_use:
                    continue
                if now - entry.last_used_at < max_idle_seconds:
                    continue
                expired.append(entry)
                self._sessions.pop(session_key, None)

        for entry in expired:
            self._close_client(entry.client)

        return len(expired)

    def close_all(self) -> None:
        with self._lock:
            entries = list(self._sessions.values())
            self._sessions.clear()
        for entry in entries:
            self._close_client(entry.client)

    def cached_session_count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def _connect(self, request: ForwardRequest) -> paramiko.SSHClient:
        client = self._client_factory()
        self._host_key_store.load_into(client)
        client.set_missing_host_key_policy(self._host_key_store.create_policy())
        client.connect(
            hostname=request.server,
            port=request.port,
            username=request.id,
            password=request.password,
            look_for_keys=False,
            allow_agent=False,
            timeout=self._connect_timeout_seconds,
            banner_timeout=self._connect_timeout_seconds,
            auth_timeout=self._connect_timeout_seconds,
        )
        return client

    def _make_session_key(self, request: ForwardRequest) -> str:
        raw_key = "\0".join(
            [request.server, str(request.port), request.id, request.password]
        )
        return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    def _get_connect_lock(self, session_key: str) -> threading.Lock:
        with self._lock:
            lock = self._connect_locks.get(session_key)
            if lock is None:
                lock = threading.Lock()
                self._connect_locks[session_key] = lock
            return lock

    @staticmethod
    def _transport_is_alive(client: paramiko.SSHClient) -> bool:
        transport = client.get_transport()
        return bool(transport and transport.is_active())

    @staticmethod
    def _close_client(client: paramiko.SSHClient) -> None:
        try:
            client.close()
        except Exception:
            pass

