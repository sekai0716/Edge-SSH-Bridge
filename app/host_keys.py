from __future__ import annotations

import sys
import threading
from pathlib import Path

import paramiko
from paramiko.hostkeys import HostKeys


class TofuHostKeyStore:
    def __init__(
        self,
        path: Path,
        fallback_path: Path | None = None,
    ) -> None:
        self._requested_path = path
        self._fallback_path = fallback_path or Path("/tmp/known_hosts")
        self._active_path: Path | None = None
        self._warned_fallback = False
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._active_path or self._requested_path

    def load_into(self, client: paramiko.SSHClient) -> None:
        with self._lock:
            path = self._ensure_available_path()
            client.load_host_keys(str(path))

    def create_policy(self) -> "_PersistingMissingHostKeyPolicy":
        return _PersistingMissingHostKeyPolicy(self)

    def add_host_key(self, hostname: str, key: paramiko.PKey) -> None:
        with self._lock:
            host_keys = HostKeys()
            path = self._ensure_available_path()
            if path.stat().st_size > 0:
                host_keys.load(str(path))
            host_keys.add(hostname, key.get_name(), key)
            host_keys.save(str(path))

    def _ensure_available_path(self) -> Path:
        if self._active_path is not None:
            return self._active_path

        try:
            self._ensure_file(self._requested_path)
            self._active_path = self._requested_path
            return self._active_path
        except PermissionError:
            self._ensure_file(self._fallback_path)
            self._active_path = self._fallback_path
            if not self._warned_fallback:
                print(
                    (
                        "known_hosts path is not writable; "
                        f"falling back to {self._fallback_path}"
                    ),
                    file=sys.stderr,
                )
                self._warned_fallback = True
            return self._active_path

    @staticmethod
    def _ensure_file(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)


class _PersistingMissingHostKeyPolicy(paramiko.MissingHostKeyPolicy):
    def __init__(self, store: TofuHostKeyStore) -> None:
        self._store = store

    def missing_host_key(
        self,
        client: paramiko.SSHClient,
        hostname: str,
        key: paramiko.PKey,
    ) -> None:
        self._store.add_host_key(hostname, key)
        client.get_host_keys().add(hostname, key.get_name(), key)
