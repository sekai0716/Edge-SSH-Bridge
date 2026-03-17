from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    host: str = "0.0.0.0"
    port: int = 8099
    connect_timeout_seconds: int = 10
    default_command_timeout_seconds: int = 30
    cleanup_interval_seconds: int = 60
    session_idle_seconds: int = 60
    known_hosts_path: Path = Path("/data/known_hosts")
    enable_cleanup_task: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            host=os.getenv("HOST", cls.host),
            port=int(os.getenv("PORT", str(cls.port))),
            connect_timeout_seconds=int(
                os.getenv(
                    "CONNECT_TIMEOUT_SECONDS",
                    str(cls.connect_timeout_seconds),
                )
            ),
            default_command_timeout_seconds=int(
                os.getenv(
                    "DEFAULT_COMMAND_TIMEOUT_SECONDS",
                    str(cls.default_command_timeout_seconds),
                )
            ),
            cleanup_interval_seconds=int(
                os.getenv(
                    "CLEANUP_INTERVAL_SECONDS",
                    str(cls.cleanup_interval_seconds),
                )
            ),
            session_idle_seconds=int(
                os.getenv("SESSION_IDLE_SECONDS", str(cls.session_idle_seconds))
            ),
            known_hosts_path=Path(
                os.getenv("KNOWN_HOSTS_PATH", str(cls.known_hosts_path))
            ),
            enable_cleanup_task=os.getenv("ENABLE_CLEANUP_TASK", "true").lower()
            not in {"0", "false", "no"},
        )

