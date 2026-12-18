"""Minimal Source-RCON client for Minecraft (no third-party dependency).

Only `ufa ...` commands are allowed through `BridgeClient`; the raw client is kept private
so nothing else in the agent can send arbitrary server commands.
"""
from __future__ import annotations

import json
import re
import socket
import struct
import threading
from dataclasses import dataclass

_TYPE_AUTH = 3
_TYPE_EXEC = 2
_COLOR = re.compile(r"§.")


class RconError(Exception):
    """Transport-level failure (server down, auth failed, timeout)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class _RawRcon:
    def __init__(self, host: str, port: int, password: str, timeout: float = 5.0):
        self.host, self.port, self.password, self.timeout = host, port, password, timeout
        self._sock: socket.socket | None = None
        self._req = 0
        self._lock = threading.Lock()

    def _send(self, ptype: int, body: str) -> int:
        self._req += 1
        payload = struct.pack("<ii", self._req, ptype) + body.encode("utf-8") + b"\x00\x00"
        self._sock.sendall(struct.pack("<i", len(payload)) + payload)
        return self._req

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise RconError("connection_closed")
            buf += chunk
        return buf

    def _recv(self) -> tuple[int, int, str]:
        (length,) = struct.unpack("<i", self._recv_exact(4))
        data = self._recv_exact(length)
        req_id, ptype = struct.unpack("<ii", data[:8])
        return req_id, ptype, data[8:-2].decode("utf-8", errors="replace")

    def connect(self) -> None:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:
            raise RconError("server_unreachable", str(e)) from e
        rid = self._send(_TYPE_AUTH, self.password)
        while True:
            got, ptype, _ = self._recv()
            if ptype == 2:  # auth response
                if got == -1:
                    self.close()
                    raise RconError("auth_failed", "wrong RCON password")
                if got == rid:
                    return

    def close(self) -> None:
        if self._sock:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def command(self, cmd: str, expect_json: bool = False) -> str:
        """Send ONE packet and read the reply.

        Replies over 4 KB arrive split into several packets. With expect_json=True we keep reading
        until the text ends with a complete JSON line (every UFAgentBridge reply does). We do not
        send an extra "sentinel" packet: vanilla RCON sometimes drops the connection when two
        packets arrive back to back.
        """
        with self._lock:
            try:
                if self._sock is None:
                    self.connect()
                rid = self._send(_TYPE_EXEC, cmd)
                parts: list[str] = []
                while True:
                    got, _, body = self._recv()
                    if got != rid:
                        continue
                    parts.append(body)
                    if not expect_json:
                        return "".join(parts)
                    text = "".join(parts).rstrip()
                    last = text.splitlines()[-1] if text else ""
                    if last.startswith("{"):
                        try:
                            json.loads(_COLOR.sub("", last))
                            return text
                        except json.JSONDecodeError:
                            pass  # JSON continues in the next packet
                    elif text and len(body) < 4000:
                        return text  # short non-JSON reply (e.g. "Unknown command")
            except socket.timeout as e:
                self.close()
                raise RconError("timeout", f"no reply within {self.timeout}s") from e
            except OSError as e:
                self.close()
                raise RconError("server_unreachable", str(e)) from e
            except RconError:
                self.close()
                raise


@dataclass
class BridgeReply:
    ok: bool
    data: object = None
    error: str | None = None
    detail: str | None = None

    def as_dict(self) -> dict:
        if self.ok:
            return {"ok": True, "data": self.data}
        return {"ok": False, "error": self.error, "detail": self.detail}


class BridgeClient:
    """Talks only to the UFAgentBridge plugin (`/ufa ...`). Anything else is refused here."""

    _SAFE_ARG = re.compile(r"^[\w:\-.]{1,48}$")

    def __init__(self, host: str, port: int, password: str, timeout: float = 5.0, allow_debug: bool = False):
        self._raw = _RawRcon(host, port, password, timeout)
        self._allow_debug = allow_debug  # only test scripts set this; the agent's client never does

    def call(self, *args: str, free_text: str | None = None) -> BridgeReply:
        if args and args[0].lower() == "debug" and not self._allow_debug:
            return BridgeReply(False, error="forbidden", detail="debug commands are test-only")
        for a in args:
            if not self._SAFE_ARG.match(a):
                return BridgeReply(False, error="bad_args", detail=f"unsafe argument: {a!r}")
        cmd = "ufa " + " ".join(args)
        if free_text is not None:
            cleaned = free_text.replace("\n", " ").replace("§", "").strip()
            cmd += " " + cleaned
        text = _COLOR.sub("", self._raw.command(cmd, expect_json=True)).strip()
        # Broadcasts also echo to the console sender, so the JSON is the last line starting with "{".
        json_lines = [ln for ln in text.splitlines() if ln.startswith("{")]
        if not json_lines:
            return BridgeReply(False, error="bad_reply", detail=text[:200])
        try:
            obj = json.loads(json_lines[-1])
        except json.JSONDecodeError:
            return BridgeReply(False, error="bad_reply", detail=text[:200])
        return BridgeReply(bool(obj.get("ok")), obj.get("data"), obj.get("error"), obj.get("detail"))

    def close(self) -> None:
        self._raw.close()
