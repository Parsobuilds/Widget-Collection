from __future__ import annotations

import concurrent.futures
import hashlib
import hmac
import http.server
import json
import os
import secrets
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

MAX_COMMAND_BODY_BYTES = 65536


class IpcCommandError(ValueError):
    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = int(status_code)


@dataclass(frozen=True)
class ArtPayload:
    data: bytes
    content_type: str
    etag: str


def detect_image_mime(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def make_art_payload(data: bytes, content_type: str) -> ArtPayload:
    etag = hashlib.sha256(data).hexdigest()[:16]
    return ArtPayload(data=data, content_type=content_type, etag=etag)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class _LoopbackHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[http.server.BaseHTTPRequestHandler],
        owner: NowPlayingIpcServer,
    ) -> None:
        self.owner = owner
        super().__init__(server_address, handler_class)


class _IpcRequestHandler(http.server.BaseHTTPRequestHandler):
    server: _LoopbackHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return False
        provided = header[7:].strip()
        if not provided:
            return False
        return hmac.compare_digest(provided, self.server.owner.token)

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self._send_json(401, {"error": "Unauthorized"})
        return False

    def do_GET(self) -> None:
        if not self._require_auth():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == "/state":
            self._send_json(200, self.server.owner.get_state())
            return
        if path == "/art":
            art = self.server.owner.get_art()
            if art is None:
                self._send_json(404, {"error": "No album art available"})
                return
            quoted_etag = f'"{art.etag}"'
            inm = (self.headers.get("If-None-Match") or "").strip()
            if inm and inm.strip('"') == art.etag:
                self.send_response(304)
                self.send_header("ETag", quoted_etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", art.content_type)
            self.send_header("Content-Length", str(len(art.data)))
            self.send_header("ETag", quoted_etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(art.data)
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        if not self._require_auth():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path != "/command":
            self._send_json(404, {"error": "Not found"})
            return
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len) if raw_len is not None else 0
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return
        if length < 0 or length > MAX_COMMAND_BODY_BYTES:
            self._send_json(413, {"error": "Request body too large"})
            return
        raw_body = self.rfile.read(length) if length > 0 else b""
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else None
        except (UnicodeDecodeError, ValueError):
            self._send_json(400, {"error": "Invalid JSON body"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"error": "Command body must be a JSON object"})
            return
        try:
            state = self.server.owner.dispatch_command(payload)
        except IpcCommandError as exc:
            self._send_json(exc.status_code, {"error": str(exc)})
            return
        except concurrent.futures.TimeoutError:
            self._send_json(504, {"error": "Command timed out"})
            return
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})
            return
        self._send_json(200, state)


class NowPlayingIpcServer:
    def __init__(
        self,
        ipc_path: str | Path,
        command_dispatcher: Callable[[dict[str, Any]], dict[str, Any]],
        initial_state: dict[str, Any] | None = None,
        initial_art: ArtPayload | None = None,
    ) -> None:
        self.ipc_path = Path(ipc_path)
        self._command_dispatcher = command_dispatcher
        self.token = secrets.token_hex(16)
        self.host = "127.0.0.1"
        self.port = 0
        self._lock = threading.Lock()
        self._state: dict[str, Any] = dict(initial_state or {})
        self._art: ArtPayload | None = initial_art
        self._httpd: _LoopbackHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._stopped = False

    def start(self) -> None:
        if self._httpd is not None:
            return
        self._stopped = False
        httpd = _LoopbackHTTPServer((self.host, 0), _IpcRequestHandler, self)
        self._httpd = httpd
        self.port = int(httpd.server_address[1])
        info = {
            "host": self.host,
            "port": self.port,
            "token": self.token,
            "pid": os.getpid(),
        }
        _write_json_atomic(self.ipc_path, info)
        thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="NowPlayingIPC",
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        httpd, self._httpd = self._httpd, None
        thread, self._thread = self._thread, None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            try:
                thread.join(timeout=1.5)
            except Exception:
                pass
        self._remove_ipc_file()

    def _remove_ipc_file(self) -> None:
        try:
            if not self.ipc_path.exists():
                return
            try:
                raw = json.loads(self.ipc_path.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict) and raw.get("token") not in (None, self.token):
                    return
            except (OSError, ValueError):
                pass
            self.ipc_path.unlink(missing_ok=True)
        except OSError:
            pass

    def update_state(self, state: dict[str, Any]) -> None:
        snapshot = dict(state)
        with self._lock:
            self._state = snapshot

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def update_art(self, art: ArtPayload | None) -> None:
        with self._lock:
            self._art = art

    def get_art(self) -> ArtPayload | None:
        with self._lock:
            return self._art

    def dispatch_command(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._stopped:
            raise IpcCommandError("IPC server stopped", status_code=503)
        return self._command_dispatcher(payload)
