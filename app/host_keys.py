from __future__ import annotations

import threading
from pathlib import Path

import paramiko
from paramiko.hostkeys import HostKeys


class TofuHostKeyStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._ensure_file()

    @property
    def path(self) -> Path:
        return self._path

    def load_into(self, client: paramiko.SSHClient) -> None:
        with self._lock:
            self._ensure_file()
            client.load_host_keys(str(self._path))

    def create_policy(self) -> "_PersistingMissingHostKeyPolicy":
        return _PersistingMissingHostKeyPolicy(self)

    def add_host_key(self, hostname: str, key: paramiko.PKey) -> None:
        with self._lock:
            host_keys = HostKeys()
            self._ensure_file()
            if self._path.stat().st_size > 0:
                host_keys.load(str(self._path))
            host_keys.add(hostname, key.get_name(), key)
            host_keys.save(str(self._path))

    def _ensure_file(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.touch(exist_ok=True)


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

