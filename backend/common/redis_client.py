"""Minimal zero-dependency RESP2 Redis client for air-gapped deployments."""
from __future__ import annotations

import logging
import select
import socket
import threading
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)


class RedisProtocolError(RuntimeError):
    """Raised when Redis returns an error reply or malformed RESP2 frame."""


class _StopRequested(Exception):
    """Internal control-flow signal when Pub/Sub stop_event is set."""


class _SelectSocketReader:
    """RESP2 reader backed by select.select() + recv(), avoiding BufferedReader timeout poisoning."""

    def __init__(self, sock: socket.socket, stop_event: threading.Event, poll_timeout: float = 0.5) -> None:
        self._sock = sock
        self._stop_event = stop_event
        self._poll_timeout = poll_timeout
        self._buf = bytearray()

    def _fill(self) -> None:
        while not self._stop_event.is_set():
            readable, _, _ = select.select([self._sock], [], [], self._poll_timeout)
            if not readable:
                continue
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("Redis connection closed unexpectedly")
            self._buf.extend(chunk)
            return
        raise _StopRequested()

    def readline(self) -> bytes:
        while True:
            idx = self._buf.find(b"\n")
            if idx != -1:
                line = bytes(self._buf[: idx + 1])
                del self._buf[: idx + 1]
                return line
            self._fill()

    def read(self, n: int) -> bytes:
        while len(self._buf) < n:
            self._fill()
        data = bytes(self._buf[:n])
        del self._buf[:n]
        return data


def _encode_command(*parts: Any) -> bytes:
    chunks = [f"*{len(parts)}\r\n".encode("ascii")]
    for part in parts:
        raw = part if isinstance(part, bytes) else str(part).encode("utf-8")
        chunks.append(f"${len(raw)}\r\n".encode("ascii"))
        chunks.append(raw)
        chunks.append(b"\r\n")
    return b"".join(chunks)


def _read_line(sock_file) -> bytes:
    line = sock_file.readline()
    if not line:
        raise ConnectionError("Redis connection closed unexpectedly")
    if line.endswith(b"\r\n"):
        return line[:-2]
    if line.endswith(b"\n"):
        return line[:-1]
    return line


def _read_reply(sock_file) -> Any:
    line = _read_line(sock_file)
    if not line:
        raise RedisProtocolError("empty RESP2 reply")
    prefix = line[:1]
    payload = line[1:]
    if prefix == b"+":
        return payload.decode("utf-8", errors="replace")
    if prefix == b"-":
        raise RedisProtocolError(payload.decode("utf-8", errors="replace"))
    if prefix == b":":
        return int(payload)
    if prefix == b"$":
        length = int(payload)
        if length == -1:
            return None
        data = sock_file.read(length)
        if len(data) != length:
            raise ConnectionError("truncated RESP2 bulk string")
        crlf = sock_file.read(2)
        if crlf != b"\r\n":
            raise RedisProtocolError("invalid RESP2 bulk terminator")
        return data.decode("utf-8", errors="replace")
    if prefix == b"*":
        count = int(payload)
        if count == -1:
            return None
        return [_read_reply(sock_file) for _ in range(count)]
    raise RedisProtocolError(f"unexpected RESP2 prefix: {prefix!r}")


class RedisClient:
    """Thread-safe RESP2 client supporting commands, Lua EVAL, PUBLISH, and SUBSCRIBE."""

    def __init__(self, url: str, *, timeout: float = 2.0) -> None:
        parsed = urlsplit(url)
        if parsed.scheme not in {"redis", "rediss"}:
            raise ValueError(f"unsupported Redis URL scheme: {parsed.scheme!r}")
        if parsed.scheme == "rediss":
            raise ValueError("TLS rediss:// requires an explicit TLS wrapper; use redis:// on internal network")
        self.url = url
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 6379
        self.username = unquote(parsed.username) if parsed.username else None
        self.password = unquote(parsed.password) if parsed.password else None
        path = (parsed.path or "/0").lstrip("/")
        self.db = int(path) if path else 0
        self.timeout = timeout
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._file = None

    def _connect(self, *, timeout: float | None = None) -> tuple[socket.socket, Any]:
        sock = socket.create_connection((self.host, self.port), timeout=timeout or self.timeout)
        sock.settimeout(timeout or self.timeout)
        sock_file = sock.makefile("rb")
        try:
            if self.password is not None:
                if self.username:
                    sock.sendall(_encode_command("AUTH", self.username, self.password))
                else:
                    sock.sendall(_encode_command("AUTH", self.password))
                _read_reply(sock_file)
            if self.db:
                sock.sendall(_encode_command("SELECT", self.db))
                _read_reply(sock_file)
            return sock, sock_file
        except Exception:
            try:
                sock_file.close()
            finally:
                sock.close()
            raise

    def _ensure_conn(self) -> tuple[socket.socket, Any]:
        if self._sock is None or self._file is None:
            self._sock, self._file = self._connect()
        return self._sock, self._file

    def _drop_conn(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
            self._file = None
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def execute(self, *command: Any) -> Any:
        with self._lock:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    sock, sock_file = self._ensure_conn()
                    sock.sendall(_encode_command(*command))
                    return _read_reply(sock_file)
                except (OSError, ConnectionError) as exc:
                    last_exc = exc
                    self._drop_conn()
                    if attempt == 1:
                        raise
            raise RuntimeError("Redis command failed") from last_exc

    def ping(self) -> bool:
        return self.execute("PING") == "PONG"

    def incr(self, key: str) -> int:
        return int(self.execute("INCR", key))

    def expire(self, key: str, seconds: int) -> bool:
        return bool(self.execute("EXPIRE", key, int(seconds)))

    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        return self.execute("EVAL", script, int(numkeys), *keys_and_args)

    def publish(self, channel: str, message: str) -> int:
        return int(self.execute("PUBLISH", channel, message))

    def subscribe_loop(
        self,
        channel: str,
        on_message: Callable[[str], None],
        stop_event: threading.Event,
        *,
        ready_event: threading.Event | None = None,
        retry_delay: float = 0.25,
    ) -> None:
        """Blocking loop intended for a daemon thread; reconnects until stop_event is set."""
        while not stop_event.is_set():
            sock = None
            sock_file = None
            try:
                sock, sock_file = self._connect(timeout=1.0)
                try:
                    sock_file.close()
                except OSError:
                    pass
                sock_file = None
                sock.settimeout(None)
                reader = _SelectSocketReader(sock, stop_event, poll_timeout=0.5)
                sock.sendall(_encode_command("SUBSCRIBE", channel))
                confirm = _read_reply(reader)
                if not isinstance(confirm, list) or not confirm or confirm[0] != "subscribe":
                    raise RedisProtocolError(f"unexpected subscribe reply: {confirm!r}")
                if ready_event is not None:
                    ready_event.set()
                while not stop_event.is_set():
                    frame = _read_reply(reader)
                    if (isinstance(frame, list) and len(frame) >= 3
                            and frame[0] == "message" and frame[1] == channel):
                        on_message(str(frame[2]))
            except _StopRequested:
                break
            except Exception as exc:  # noqa: BLE001
                if not stop_event.is_set():
                    logger.warning("Redis Pub/Sub subscriber error on %s: %s", channel, type(exc).__name__)
                    stop_event.wait(retry_delay)
            finally:
                if sock_file is not None:
                    try:
                        sock_file.close()
                    except OSError:
                        pass
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    def close(self) -> None:
        with self._lock:
            self._drop_conn()
