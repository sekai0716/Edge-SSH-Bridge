from __future__ import annotations

import configparser
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import paramiko
from fastapi.testclient import TestClient

from app.host_keys import TofuHostKeyStore
from app.main import create_app
from app.models import ForwardRequest
from app.service import SSHBridgeService
from app.session_manager import SessionManager
from app.settings import Settings

DEFAULT_DEVINFO_PATH = Path(__file__).resolve().parents[3] / "devinfo.cfg"


class ManualClock:
    def __init__(self, start: float = 0.0) -> None:
        self._now = start

    def time(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


class NoopHostKeyStore:
    def load_into(self, client: object) -> None:
        if hasattr(client, "load_host_keys"):
            client.load_host_keys("/dev/null")

    def create_policy(self) -> object:
        return object()


class FakeTransport:
    def __init__(self) -> None:
        self.active = True

    def is_active(self) -> bool:
        return self.active


class FakeChannel:
    def __init__(
        self,
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        exit_code: int = 0,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self._exit_code = exit_code
        self.closed = False

    def recv_ready(self) -> bool:
        return bool(self._stdout)

    def recv(self, size: int) -> bytes:
        chunk = self._stdout[:size]
        self._stdout = self._stdout[size:]
        return chunk

    def recv_stderr_ready(self) -> bool:
        return bool(self._stderr)

    def recv_stderr(self, size: int) -> bytes:
        chunk = self._stderr[:size]
        self._stderr = self._stderr[size:]
        return chunk

    def exit_status_ready(self) -> bool:
        return not self._stdout and not self._stderr

    def recv_exit_status(self) -> int:
        return self._exit_code

    def close(self) -> None:
        self.closed = True


class FakeStream:
    def __init__(self, channel: FakeChannel | None = None) -> None:
        self.channel = channel
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeRegistry:
    def __init__(self) -> None:
        self.connect_behaviors: dict[tuple[str, int, str, str], object] = {}
        self.command_behaviors: dict[
            tuple[str, int, str, str, str],
            object,
        ] = {}
        self.created_clients: list[FakeClient] = []
        self.closed_clients: list[FakeClient] = []
        self.connect_attempts: list[tuple[str, int, str, str]] = []
        self.exec_attempts: list[tuple[str, int, str, str, str]] = []


class FakeClient:
    def __init__(self, registry: FakeRegistry) -> None:
        self._registry = registry
        self._transport = FakeTransport()
        self._host_keys = paramiko.HostKeys()
        self.server = ""
        self.port = 22
        self.username = ""
        self.password = ""

    def load_host_keys(self, _: str) -> None:
        return None

    def set_missing_host_key_policy(self, _: object) -> None:
        return None

    def get_host_keys(self) -> paramiko.HostKeys:
        return self._host_keys

    def connect(
        self,
        *,
        hostname: str,
        port: int,
        username: str,
        password: str,
        **_: object,
    ) -> None:
        self._registry.connect_attempts.append(
            (hostname, port, username, password)
        )
        behavior = self._registry.connect_behaviors.get(
            (hostname, port, username, password)
        )
        if isinstance(behavior, Exception):
            raise behavior
        if callable(behavior):
            behavior(self, hostname, port, username, password)

        self.server = hostname
        self.port = port
        self.username = username
        self.password = password

    def exec_command(
        self,
        command: str,
        timeout: int | None = None,
    ) -> tuple[FakeStream, FakeStream, FakeStream]:
        del timeout
        self._registry.exec_attempts.append(
            (self.server, self.port, self.username, self.password, command)
        )
        behavior = self._registry.command_behaviors.get(
            (self.server, self.port, self.username, self.password, command)
        )
        if isinstance(behavior, Exception):
            raise behavior
        if callable(behavior):
            return behavior(self, command)

        stdout, stderr, exit_code = (
            behavior
            if behavior is not None
            else (f"executed:{command}\n".encode("utf-8"), b"", 0)
        )
        channel = FakeChannel(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
        )
        return FakeStream(), FakeStream(channel), FakeStream(channel)

    def get_transport(self) -> FakeTransport:
        return self._transport

    def close(self) -> None:
        self._transport.active = False
        self._registry.closed_clients.append(self)


class FakeClientFactory:
    def __init__(self, registry: FakeRegistry) -> None:
        self._registry = registry

    def __call__(self) -> FakeClient:
        client = FakeClient(self._registry)
        self._registry.created_clients.append(client)
        return client


class BridgeApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.clock = ManualClock()
        self.registry = FakeRegistry()
        self.manager = SessionManager(
            host_key_store=NoopHostKeyStore(),
            connect_timeout_seconds=10,
            client_factory=FakeClientFactory(self.registry),
            time_fn=self.clock.time,
        )
        self.service = SSHBridgeService(
            session_manager=self.manager,
            default_command_timeout_seconds=30,
            time_fn=self.clock.time,
            sleep_fn=lambda _: None,
        )
        self.settings = Settings(
            known_hosts_path=Path(self.temp_dir.name) / "known_hosts",
            enable_cleanup_task=False,
        )
        self.app = create_app(
            settings=self.settings,
            session_manager=self.manager,
            service=self.service,
        )
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self.temp_dir.cleanup()

    def test_get_request_reuses_live_session(self) -> None:
        params = {
            "server": "nas.local",
            "id": "user",
            "password": "pw",
            "command": "uptime",
        }

        first = self.client.get("/api/forward", params=params)
        second = self.client.get("/api/forward", params=params)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertFalse(first.json()["session_reused"])
        self.assertTrue(second.json()["session_reused"])
        self.assertEqual(len(self.registry.created_clients), 1)

    def test_post_request_uses_default_port(self) -> None:
        response = self.client.post(
            "/api/forward",
            json={
                "server": "nas.local",
                "id": "user",
                "password": "pw",
                "command": "hostname",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["stdout"], "executed:hostname\n")
        self.assertEqual(
            self.registry.connect_attempts[0],
            ("nas.local", 22, "user", "pw"),
        )

    def test_invalid_request_returns_400(self) -> None:
        response = self.client.get(
            "/api/forward",
            params={
                "server": "nas.local",
                "id": "user",
                "command": "uptime",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error_type"], "invalid_request")

    def test_auth_failure_returns_502(self) -> None:
        self.registry.connect_behaviors[("nas.local", 22, "user", "pw")] = (
            paramiko.AuthenticationException("bad password")
        )

        response = self.client.get(
            "/api/forward",
            params={
                "server": "nas.local",
                "id": "user",
                "password": "pw",
                "command": "uptime",
            },
        )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error_type"], "auth_failed")

    def test_host_key_mismatch_returns_409(self) -> None:
        key_one = paramiko.RSAKey.generate(1024)
        key_two = paramiko.RSAKey.generate(1024)
        self.registry.connect_behaviors[("nas.local", 22, "user", "pw")] = (
            paramiko.BadHostKeyException("nas.local", key_one, key_two)
        )

        response = self.client.get(
            "/api/forward",
            params={
                "server": "nas.local",
                "id": "user",
                "password": "pw",
                "command": "uptime",
            },
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error_type"], "host_key_mismatch")

    def test_command_timeout_returns_504(self) -> None:
        def raise_timeout(*, entry: object, command: str, timeout_seconds: int):
            del entry, command, timeout_seconds
            raise socket.timeout("command timed out")

        self.service._execute_command = raise_timeout

        response = self.client.get(
            "/api/forward",
            params={
                "server": "nas.local",
                "id": "user",
                "password": "pw",
                "command": "sleep 60",
            },
        )

        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.json()["error_type"], "command_timeout")


class SessionBehaviorTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = ManualClock()
        self.registry = FakeRegistry()
        self.manager = SessionManager(
            host_key_store=NoopHostKeyStore(),
            connect_timeout_seconds=10,
            client_factory=FakeClientFactory(self.registry),
            time_fn=self.clock.time,
        )
        self.service = SSHBridgeService(
            session_manager=self.manager,
            default_command_timeout_seconds=30,
            time_fn=self.clock.time,
            sleep_fn=lambda _: None,
        )

    def test_idle_session_is_reused_before_cleanup_runs(self) -> None:
        request = ForwardRequest(
            server="nas.local",
            id="user",
            password="pw",
            command="uptime",
        )

        first = self.service.forward(request)
        self.clock.advance(120)
        second = self.service.forward(request)

        self.assertFalse(first["session_reused"])
        self.assertTrue(second["session_reused"])
        self.assertEqual(len(self.registry.created_clients), 1)

    def test_cleanup_closes_unused_idle_session(self) -> None:
        request = ForwardRequest(
            server="nas.local",
            id="user",
            password="pw",
            command="uptime",
        )

        self.service.forward(request)
        self.clock.advance(61)

        removed = self.manager.cleanup_idle_sessions(60)

        self.assertEqual(removed, 1)
        self.assertEqual(self.manager.cached_session_count(), 0)
        self.assertEqual(len(self.registry.closed_clients), 1)

    def test_dead_transport_creates_new_session(self) -> None:
        request = ForwardRequest(
            server="nas.local",
            id="user",
            password="pw",
            command="uptime",
        )

        first = self.service.forward(request)
        self.registry.created_clients[0].get_transport().active = False
        second = self.service.forward(request)

        self.assertFalse(first["session_reused"])
        self.assertFalse(second["session_reused"])
        self.assertEqual(len(self.registry.created_clients), 2)

    def test_different_credentials_create_distinct_sessions(self) -> None:
        request_one = ForwardRequest(
            server="nas.local",
            id="user",
            password="pw1",
            command="uptime",
        )
        request_two = ForwardRequest(
            server="nas.local",
            id="user",
            password="pw2",
            command="uptime",
        )

        self.service.forward(request_one)
        self.service.forward(request_two)

        self.assertEqual(len(self.registry.created_clients), 2)
        self.assertEqual(self.manager.cached_session_count(), 2)


class ConcurrencyTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = FakeRegistry()
        self.manager = SessionManager(
            host_key_store=NoopHostKeyStore(),
            connect_timeout_seconds=10,
            client_factory=FakeClientFactory(self.registry),
        )
        self.service = SSHBridgeService(
            session_manager=self.manager,
            default_command_timeout_seconds=30,
        )

    def test_same_session_requests_are_serialized(self) -> None:
        request = ForwardRequest(
            server="nas.local",
            id="user",
            password="pw",
            command="uptime",
        )
        current = 0
        max_current = 0
        counter_lock = threading.Lock()

        def fake_execute(*, entry: object, command: str, timeout_seconds: int):
            del entry, command, timeout_seconds
            nonlocal current, max_current
            with counter_lock:
                current += 1
                max_current = max(max_current, current)
            time.sleep(0.1)
            with counter_lock:
                current -= 1
            return "ok\n", "", 0

        self.service._execute_command = fake_execute

        threads = [
            threading.Thread(target=self.service.forward, args=(request,)),
            threading.Thread(target=self.service.forward, args=(request,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(max_current, 1)

    def test_different_sessions_can_run_in_parallel(self) -> None:
        request_one = ForwardRequest(
            server="nas.local",
            id="user",
            password="pw1",
            command="uptime",
        )
        request_two = ForwardRequest(
            server="nas.local",
            id="user",
            password="pw2",
            command="uptime",
        )
        barrier = threading.Barrier(2)
        current = 0
        max_current = 0
        counter_lock = threading.Lock()

        def fake_execute(*, entry: object, command: str, timeout_seconds: int):
            del entry, command, timeout_seconds
            nonlocal current, max_current
            barrier.wait(timeout=1)
            with counter_lock:
                current += 1
                max_current = max(max_current, current)
            time.sleep(0.1)
            with counter_lock:
                current -= 1
            return "ok\n", "", 0

        self.service._execute_command = fake_execute

        threads = [
            threading.Thread(target=self.service.forward, args=(request_one,)),
            threading.Thread(target=self.service.forward, args=(request_two,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(max_current, 2)


class TofuHostKeyStoreTestCase(unittest.TestCase):
    def test_unknown_host_key_is_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            known_hosts_path = Path(temp_dir) / "known_hosts"
            store = TofuHostKeyStore(known_hosts_path)
            first_client = paramiko.SSHClient()
            second_client = paramiko.SSHClient()
            host_key = paramiko.RSAKey.generate(1024)

            store.load_into(first_client)
            store.create_policy().missing_host_key(
                first_client,
                "nas.local",
                host_key,
            )

            store.load_into(second_client)

            self.assertIn("nas.local", second_client.get_host_keys())
            self.assertTrue(known_hosts_path.exists())

    def test_falls_back_when_requested_path_is_not_writable(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            requested_dir = Path(temp_dir) / "blocked"
            fallback_dir = Path(temp_dir) / "fallback"
            requested_dir.mkdir()
            requested_dir.chmod(0o500)
            requested_path = requested_dir / "known_hosts"
            fallback_path = fallback_dir / "known_hosts"
            store = TofuHostKeyStore(
                requested_path,
                fallback_path=fallback_path,
            )
            client = paramiko.SSHClient()

            try:
                store.load_into(client)
            finally:
                requested_dir.chmod(0o700)

            self.assertEqual(store.path, fallback_path)
            self.assertTrue(fallback_path.exists())


class LiveSshIntegrationTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.devinfo = load_devinfo()
        if cls.devinfo is None:
            raise unittest.SkipTest(
                "Live SSH test is disabled or devinfo.cfg is incomplete"
            )

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings = Settings(
            known_hosts_path=Path(self.temp_dir.name) / "known_hosts",
            enable_cleanup_task=False,
        )
        self.app = create_app(settings=self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self.temp_dir.cleanup()

    def test_live_forward_request_and_session_reuse(self) -> None:
        payload = {
            "server": self.devinfo["server"],
            "port": self.devinfo["port"],
            "id": self.devinfo["id"],
            "password": self.devinfo["password"],
            "command": self.devinfo["command"],
            "timeout_seconds": self.devinfo["timeout_seconds"],
        }

        first = self.client.post("/api/forward", json=payload)
        second = self.client.post("/api/forward", json=payload)

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertFalse(first.json()["session_reused"])
        self.assertTrue(second.json()["session_reused"])

        expected_fragment = self.devinfo.get("stdout_contains", "")
        if expected_fragment:
            self.assertIn(expected_fragment, second.json()["stdout"])


def load_devinfo() -> dict[str, object] | None:
    config_path = Path(
        os.environ.get("DEVINFO_PATH", str(DEFAULT_DEVINFO_PATH))
    )
    if not config_path.exists():
        return None

    parser = configparser.ConfigParser()
    parser.read(config_path, encoding="utf-8")
    if not parser.has_section("ssh_test"):
        return None

    section = parser["ssh_test"]
    if not section.getboolean("enabled", fallback=False):
        return None

    required = ("server", "id", "password")
    if any(not section.get(name, "").strip() for name in required):
        return None

    return {
        "server": section.get("server", "").strip(),
        "port": section.getint("port", fallback=22),
        "id": section.get("id", "").strip(),
        "password": section.get("password", "").strip(),
        "command": section.get(
            "command",
            fallback="echo smartthings-edge-ssh-bridge",
        ).strip(),
        "stdout_contains": section.get(
            "stdout_contains",
            fallback="smartthings-edge-ssh-bridge",
        ).strip(),
        "timeout_seconds": section.getint("timeout_seconds", fallback=30),
    }


if __name__ == "__main__":
    unittest.main()
