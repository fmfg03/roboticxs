"""Private, bounded Unix transport for the approved project-context reader.

Only the gateway UID may connect. Receipt acknowledgement precedes content.
This module never creates users, tables, grants or a default database.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import select
import socket
import socketserver
import stat
import struct
import threading
import time
from urllib.parse import urlsplit

MAX_REQUEST = 16384
MAX_RESPONSE = 32768
TIMEOUT = 5.0
RECEIPT = re.compile(r"receipt_[A-Za-z0-9_-]{1,128}\Z")
BINDING_KEYS = {"issuer", "subject_fingerprint", "client_id", "user_id", "robot_id"}
SO_PEERPIDFD = getattr(socket, "SO_PEERPIDFD", 77)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("INVALID_JSON")
        result[key] = value
    return result


def strict_json(data):
    return json.loads(data, object_pairs_hook=_unique_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("INVALID_JSON")))


def check_parents(path: Path) -> None:
    if not path.is_absolute():
        raise ValueError("ABSOLUTE_PATH_REQUIRED")
    for parent in (path.parent, *path.parent.parents):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid()):
            raise ValueError("UNSAFE_PARENT")
        sticky_tmp = parent == Path("/tmp") and info.st_uid == 0 and info.st_mode & stat.S_ISVTX
        if info.st_mode & 0o022 and not sticky_tmp:
            raise ValueError("UNSAFE_PARENT")


def load_binding(path) -> dict:
    path = Path(path)
    check_parents(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or info.st_mode & 0o077 or info.st_size > MAX_REQUEST):
            raise ValueError("UNSAFE_BINDING")
        data = strict_json(stream.read(MAX_REQUEST + 1))
    if not isinstance(data, dict) or set(data) != BINDING_KEYS:
        raise ValueError("INVALID_BINDING")
    if any(not isinstance(v, str) or not v or len(v) > 512 or any(ord(c) < 33 for c in v)
           for v in data.values()):
        raise ValueError("INVALID_BINDING")
    issuer = urlsplit(data["issuer"])
    if (issuer.scheme != "https" or not issuer.hostname or issuer.username or issuer.password
            or issuer.query or issuer.fragment or not re.fullmatch(r"[0-9a-f]{64}", data["subject_fingerprint"])):
        raise ValueError("INVALID_BINDING")
    return data


def _peer_uid(connection: socket.socket) -> int:
    return struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


def _trusted_peer(connection, expected_uid, expected_cgroup):
    try:
        pid, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != expected_uid or pid <= 0:
            return False
        if expected_cgroup is None:
            return True
        descriptor = connection.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD)
        try:
            monitor = select.poll()
            monitor.register(descriptor, select.POLLIN)
            if monitor.poll(0):
                return False
            with Path(f"/proc/{pid}/cgroup").open("rb") as info:
                memberships = info.read(2049).splitlines()
            return memberships == [f"0::{expected_cgroup}".encode()] and not monitor.poll(0)
        finally:
            os.close(descriptor)
    except OSError:
        return False


def _remaining(connection, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("CONTEXT_DEADLINE_EXCEEDED")
    connection.settimeout(remaining)


def _read_frame(stream, limit=MAX_REQUEST, *, connection=None, deadline=None):
    if connection is None:
        raw = stream.readline(limit + 1)
    else:
        raw = bytearray()
        while len(raw) <= limit:
            _remaining(connection, deadline)
            chunk = stream.read(1)
            if not chunk:
                break
            raw.extend(chunk)
            if chunk == b"\n":
                break
        _remaining(connection, deadline)
    if not raw.endswith(b"\n") or len(raw) > limit:
        raise ValueError("INVALID_FRAME")
    result = strict_json(raw)
    if not isinstance(result, dict):
        raise ValueError("INVALID_FRAME")
    return result


def _write_frame(stream, data, limit=MAX_RESPONSE):
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(raw) > limit:
        raise ValueError("RESPONSE_TOO_LARGE")
    stream.write(raw)
    stream.flush()


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = False
    block_on_close = True
    request_queue_size = 8

    def verify_request(self, request, address):
        return _trusted_peer(request, self.allowed_peer_uid, self.gateway_cgroup)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        # socketserver's default prints exceptions with arbitrary user data.
        pass


class _Handler(socketserver.StreamRequestHandler):
    timeout = TIMEOUT

    def setup(self):
        super().setup()
        self.deadline = time.monotonic() + TIMEOUT
        self.request.settimeout(TIMEOUT)

    def handle(self):
        def receipt(allowed):
            _remaining(self.request, self.deadline)
            _write_frame(self.wfile, {"stage": "receipt", "allowed": allowed})
            acknowledgement = _read_frame(self.rfile, connection=self.request, deadline=self.deadline)
            if (set(acknowledgement) != {"receipt_id"}
                    or not isinstance(acknowledgement["receipt_id"], str)
                    or not RECEIPT.fullmatch(acknowledgement["receipt_id"])):
                raise ValueError("INVALID_RECEIPT_ACK")
            return acknowledgement["receipt_id"]

        service = None
        try:
            request = _read_frame(self.rfile, connection=self.request, deadline=self.deadline)
            # Re-read the operator mapping on each call. Removal fails closed.
            from app.project_context_service import ContextService
            binding = load_binding(self.server.binding_path)
            service = ContextService(self.server.database_url, binding, daily_access=self.server.daily_access)
            data = service.read(request, receipt)
            _remaining(self.request, self.deadline)
            _write_frame(self.wfile, {"stage": "result", "data": data})
        except (OSError, ValueError, TypeError, KeyError):
            # Never send a partially constructed content payload or exception text.
            try:
                _write_frame(self.wfile, {"stage": "result", "data": {"error": "OPERATION_UNAVAILABLE"}})
            except (OSError, ValueError):
                pass
        except Exception:
            try:
                _write_frame(self.wfile, {"stage": "result", "data": {"error": "OPERATION_UNAVAILABLE"}})
            except (OSError, ValueError):
                pass
        finally:
            if service is not None:
                service.close()


class ContextSocketServer:
    def __init__(self, database_url, binding_path, socket_path, peer_uid, *, socket_gid=None,
                 daily_access=False, peer_cgroup=None):
        if not isinstance(database_url, str) or not database_url.startswith("sqlite:////"):
            raise ValueError("EXPLICIT_SQLITE_DATABASE_REQUIRED")
        if type(peer_uid) is not int or peer_uid < 0:
            raise ValueError("INVALID_PEER_UID")
        if socket_gid is not None and (type(socket_gid) is not int or socket_gid < 0):
            raise ValueError("INVALID_SOCKET_GID")
        if daily_access and (not isinstance(peer_cgroup, str) or not re.fullmatch(r"/[A-Za-z0-9._/-]{1,255}", peer_cgroup)):
            raise ValueError("DAILY_ACCESS_REQUIRES_GATEWAY_CGROUP")
        self.database_url, self.binding_path = database_url, Path(binding_path)
        self.path, self.peer_uid, self.socket_gid = Path(socket_path), peer_uid, socket_gid
        self.daily_access = daily_access
        self.peer_cgroup = peer_cgroup
        self.server = self.thread = self.inode = None

    def start(self):
        if self.server is not None:
            raise ValueError("ALREADY_STARTED")
        check_parents(self.path)
        binding = load_binding(self.binding_path)
        from app.project_context_service import ContextService
        validation = ContextService(self.database_url, binding, daily_access=self.daily_access)
        validation.close()
        if os.path.lexists(self.path):
            raise ValueError("SOCKET_PATH_ALREADY_EXISTS")
        # RuntimeDirectory is provisioned separately; do not create permissive dirs.
        server = _Server(str(self.path), _Handler)
        try:
            os.chmod(self.path, 0o660)
            if self.socket_gid is not None:
                os.chown(self.path, -1, self.socket_gid)
            server.allowed_peer_uid = self.peer_uid
            server.gateway_cgroup = self.peer_cgroup
            server.database_url, server.binding_path = self.database_url, self.binding_path
            server.daily_access = self.daily_access
            server.slots = threading.BoundedSemaphore(8)
            self.inode = self.path.lstat().st_ino
            self.server = server
            self.thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            self.thread.start()
        except BaseException:
            server.server_close()
            self.path.unlink(missing_ok=True)
            raise
        return self

    def close(self):
        if self.server is None:
            return
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=TIMEOUT + 1)
        if os.path.lexists(self.path) and self.path.lstat().st_ino == self.inode:
            self.path.unlink()
        self.server = self.thread = None


def request_context(socket_path, request, issue_receipt, *, server_uid=0):
    """Test/operator client; gateway ships an independent stdlib-only client."""
    path = Path(socket_path)
    check_parents(path)
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != server_uid or info.st_mode & 0o007:
        raise ValueError("UNSAFE_SOCKET")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        deadline = time.monotonic() + TIMEOUT
        connection.settimeout(TIMEOUT)
        connection.connect(str(path))
        if _peer_uid(connection) != server_uid:
            raise ValueError("WRONG_SERVER_UID")
        with connection.makefile("rwb") as stream:
            _write_frame(stream, request, MAX_REQUEST)
            for _ in range(3):
                frame = _read_frame(stream, MAX_RESPONSE, connection=connection, deadline=deadline)
                if set(frame) == {"stage", "allowed"} and frame["stage"] == "receipt" and type(frame["allowed"]) is bool:
                    receipt_id = issue_receipt(frame["allowed"])
                    _remaining(connection, deadline)
                    if not isinstance(receipt_id, str) or not RECEIPT.fullmatch(receipt_id):
                        raise ValueError("INVALID_RECEIPT")
                    _write_frame(stream, {"receipt_id": receipt_id}, MAX_REQUEST)
                elif set(frame) == {"stage", "data"} and frame["stage"] == "result" and isinstance(frame["data"], dict):
                    _remaining(connection, deadline)
                    return frame["data"]
                else:
                    raise ValueError("INVALID_FRAME")
            raise ValueError("TOO_MANY_FRAMES")
