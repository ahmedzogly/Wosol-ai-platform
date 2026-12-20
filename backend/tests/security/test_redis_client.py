"""Unit tests for RedisClient AUTH handling and Pub/Sub auto-resubscription (WP-8)."""
from __future__ import annotations

import logging
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.redis_client import RedisClient, RedisProtocolError  # noqa: E402


def _read_resp_command(sock_file) -> list[str] | None:
    header = sock_file.readline()
    if not header:
        return None
    assert header.startswith(b"*"), f"unexpected RESP header: {header!r}"
    count = int(header[1:].strip())
    parts: list[str] = []
    for _ in range(count):
        length_line = sock_file.readline()
        assert length_line.startswith(b"$"), f"unexpected bulk length: {length_line!r}"
        length = int(length_line[1:].strip())
        data = sock_file.read(length)
        crlf = sock_file.read(2)
        assert crlf == b"\r\n"
        parts.append(data.decode("utf-8"))
    return parts


def _encode_message(channel: str, payload: str) -> bytes:
    ch = channel.encode("utf-8")
    body = payload.encode("utf-8")
    return (
        b"*3\r\n$7\r\nmessage\r\n"
        + f"${len(ch)}\r\n".encode("ascii") + ch + b"\r\n"
        + f"${len(body)}\r\n".encode("ascii") + body + b"\r\n"
    )


class _FakeRedisServer:
    """Minimal TCP RESP2 mock supporting AUTH, SELECT, PING, and scripted SUBSCRIBE disconnects."""

    def __init__(
        self,
        *,
        expected_user: str | None = None,
        expected_password: str | None = None,
        disconnect_after_first_subscribe: bool = False,
        delayed_message: tuple[float, str] | None = None,
    ) -> None:
        self.expected_user = expected_user
        self.expected_password = expected_password
        self.disconnect_after_first_subscribe = disconnect_after_first_subscribe
        self.delayed_message = delayed_message
        self.commands_log: list[list[str]] = []
        self.subscribe_count = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(8)
        self._sock.settimeout(0.2)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        for t in self._threads:
            t.join(timeout=1.0)
        self._sock.close()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_conn, args=(conn,), daemon=True)
            self._threads.append(t)
            t.start()

    def _handle_conn(self, conn: socket.socket) -> None:
        conn.settimeout(1.0)
        sock_file = conn.makefile("rb")
        authed = self.expected_password is None
        try:
            while not self._stop.is_set():
                try:
                    cmd = _read_resp_command(sock_file)
                except socket.timeout:
                    continue
                if cmd is None:
                    break
                with self._lock:
                    self.commands_log.append(cmd)
                op = cmd[0].upper()
                if op == "AUTH":
                    if self.expected_user is not None:
                        ok = len(cmd) == 3 and cmd[1] == self.expected_user and cmd[2] == self.expected_password
                    else:
                        ok = len(cmd) == 2 and cmd[1] == self.expected_password
                    if ok:
                        authed = True
                        conn.sendall(b"+OK\r\n")
                    else:
                        conn.sendall(b"-WRONGPASS invalid username-password pair\r\n")
                elif not authed:
                    conn.sendall(b"-NOAUTH Authentication required.\r\n")
                elif op == "SELECT":
                    conn.sendall(b"+OK\r\n")
                elif op == "PING":
                    conn.sendall(b"+PONG\r\n")
                elif op == "SUBSCRIBE":
                    ch = cmd[1]
                    ch_b = ch.encode("utf-8")
                    with self._lock:
                        self.subscribe_count += 1
                        num = self.subscribe_count
                    conn.sendall(
                        b"*3\r\n$9\r\nsubscribe\r\n"
                        + f"${len(ch_b)}\r\n".encode("ascii") + ch_b + b"\r\n:1\r\n"
                    )
                    if num == 1 and self.disconnect_after_first_subscribe:
                        conn.sendall(_encode_message(ch, "msg-before-drop"))
                        # Force abrupt server-side drop to verify automatic reconnect & resubscribe.
                        return
                    if self.delayed_message is not None:
                        delay_s, delayed_payload = self.delayed_message
                        end_at = time.monotonic() + delay_s
                        while not self._stop.is_set() and time.monotonic() < end_at:
                            time.sleep(0.05)
                        if not self._stop.is_set():
                            conn.sendall(_encode_message(ch, delayed_payload))
                        while not self._stop.is_set():
                            time.sleep(0.05)
                        return
                    conn.sendall(_encode_message(ch, f"msg-after-reconnect-{num}"))
                    while not self._stop.is_set():
                        time.sleep(0.05)
                    return
                else:
                    conn.sendall(b"-ERR unknown command\r\n")
        except OSError:
            pass
        finally:
            sock_file.close()
            conn.close()


def test_redis_client_auth_password_only_and_select_db():
    srv = _FakeRedisServer(expected_password="s@cr:et/pass")
    srv.start()
    client = RedisClient(f"redis://:s%40cr%3Aet%2Fpass@127.0.0.1:{srv.port}/2", timeout=1.0)
    try:
        assert client.ping() is True
        assert srv.commands_log == [
            ["AUTH", "s@cr:et/pass"],
            ["SELECT", "2"],
            ["PING"],
        ]
    finally:
        client.close()
        srv.stop()


def test_redis_client_auth_username_and_password():
    srv = _FakeRedisServer(expected_user="wosol_app", expected_password="secret-acl-password")
    srv.start()
    client = RedisClient(f"redis://wosol_app:secret-acl-password@127.0.0.1:{srv.port}/1", timeout=1.0)
    try:
        assert client.ping() is True
        assert srv.commands_log[0] == ["AUTH", "wosol_app", "secret-acl-password"]
        assert srv.commands_log[1] == ["SELECT", "1"]
        assert srv.commands_log[2] == ["PING"]
    finally:
        client.close()
        srv.stop()


def test_redis_client_rejects_wrong_password():
    srv = _FakeRedisServer(expected_password="expected-secret")
    srv.start()
    client = RedisClient(f"redis://:wrong-secret@127.0.0.1:{srv.port}/0", timeout=1.0)
    try:
        with pytest.raises(RedisProtocolError, match="WRONGPASS"):
            client.ping()
    finally:
        client.close()
        srv.stop()


def test_redis_pubsub_auto_resubscribes_and_reauthenticates_after_disconnect(caplog):
    srv = _FakeRedisServer(
        expected_password="pubsub-secret-value",
        disconnect_after_first_subscribe=True,
    )
    srv.start()
    client = RedisClient(f"redis://:pubsub-secret-value@127.0.0.1:{srv.port}/3", timeout=1.0)
    received: list[str] = []
    stop_event = threading.Event()
    ready_event = threading.Event()
    caplog.set_level(logging.WARNING)
    thread = threading.Thread(
        target=client.subscribe_loop,
        args=("wosol:state:invalidate", received.append, stop_event),
        kwargs={"ready_event": ready_event, "retry_delay": 0.05},
        daemon=True,
    )
    try:
        thread.start()
        assert ready_event.wait(timeout=2.0)
        deadline = time.monotonic() + 3.0
        while len(received) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert received == ["msg-before-drop", "msg-after-reconnect-2"]
        assert srv.subscribe_count >= 2
        auth_cmds = [cmd for cmd in srv.commands_log if cmd[0] == "AUTH"]
        select_cmds = [cmd for cmd in srv.commands_log if cmd[0] == "SELECT"]
        assert len(auth_cmds) >= 2
        assert len(select_cmds) >= 2
        assert "pubsub-secret-value" not in caplog.text
    finally:
        stop_event.set()
        thread.join(timeout=2.5)
        client.close()
        srv.stop()


def test_redis_pubsub_idle_over_2_2s_has_zero_oserror_and_zero_reconnect(caplog):
    srv = _FakeRedisServer(delayed_message=(2.3, "msg-after-idle"))
    srv.start()
    client = RedisClient(f"redis://127.0.0.1:{srv.port}/0", timeout=1.0)
    received: list[str] = []
    stop_event = threading.Event()
    ready_event = threading.Event()
    caplog.set_level(logging.WARNING)
    thread = threading.Thread(
        target=client.subscribe_loop,
        args=("wosol:state:invalidate", received.append, stop_event),
        kwargs={"ready_event": ready_event, "retry_delay": 0.05},
        daemon=True,
    )
    try:
        thread.start()
        assert ready_event.wait(timeout=2.0)
        deadline = time.monotonic() + 5.0
        while not received and time.monotonic() < deadline:
            time.sleep(0.05)
        assert received == ["msg-after-idle"]
        assert srv.subscribe_count == 1
        assert "OSError" not in caplog.text
        assert "Redis Pub/Sub subscriber error" not in caplog.text
    finally:
        stop_event.set()
        thread.join(timeout=2.5)
        client.close()
        srv.stop()
