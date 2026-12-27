from __future__ import annotations

import concurrent.futures
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

WIDGET_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = WIDGET_DIR.parent
for cand in (str(REPO_ROOT), str(WIDGET_DIR)):
    if cand not in sys.path:
        sys.path.insert(0, cand)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

import ipc  # noqa: E402
import library  # noqa: E402
import now_playing  # noqa: E402
from backend import FakeBackend  # noqa: E402

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

EXPECTED_STATE_KEYS = {
    "status",
    "title",
    "artist",
    "album",
    "track",
    "folder",
    "default_folder",
    "position_ms",
    "duration_ms",
    "volume",
    "shuffle",
    "loop_mode",
    "normalize_volume",
    "target_lufs",
    "track_index",
    "track_count",
    "has_art",
    "art_etag",
}


def make_wav(path: Path, seconds: float = 0.2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * int(8000 * seconds))
    return path


def make_jpeg_file(path: Path) -> bytes:
    img = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("#E0662B"))
    path.parent.mkdir(parents=True, exist_ok=True)
    ok = img.save(str(path), "JPEG")
    assert ok
    return path.read_bytes()


def _http_request(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


def _http_request_pumping_qt(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(
            _http_request,
            host,
            port,
            method,
            path,
            headers=headers,
            body=body,
            timeout=timeout,
        )
        deadline = time.monotonic() + timeout + 1.0
        while not fut.done() and time.monotonic() < deadline:
            APP.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 20)
            time.sleep(0.005)
        return fut.result(timeout=1.0)


class NowPlayingIpcTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="now_playing_ipc_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = mock.patch.dict(
            os.environ,
            {"APPDATA": str(self.tmp), "XDG_CONFIG_HOME": str(self.tmp), "DESKTOP_LAYOUT_LOCK_DIR": ""},
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        wallpaper = mock.patch("widget_core.appearance.desktop_wallpaper", return_value=None)
        wallpaper.start()
        self.addCleanup(wallpaper.stop)
        library.clear_scan_cache()
        self.cfg = self.tmp / "NowPlaying" / "config.json"
        self.ipc_file = self.cfg.parent / "ipc.json"
        self.music = self.tmp / "music"
        self.tracks = [str(make_wav(self.music / f"{i:02d} song.wav")) for i in range(1, 4)]
        self.fakes: list[FakeBackend] = []

    def _factory(self, **kw):
        def _make(volume: int) -> FakeBackend:
            fb = FakeBackend(
                initial_volume=volume,
                durations_ms=kw.get("durations", {t: 120_000 for t in self.tracks}),
                available=kw.get("available", True),
            )
            self.fakes.append(fb)
            return fb

        return _make

    def _make_widget(self, *, enable_ipc: bool = True, **kw) -> now_playing.NowPlayingWidget:
        w = now_playing.NowPlayingWidget(
            config_path=self.cfg,
            register=False,
            backend_factory=self._factory(**kw),
            async_scan=False,
            async_loudness=False,
            enable_ipc=enable_ipc,
        )
        self.addCleanup(w.close)
        return w

    def _read_ipc_info(self) -> dict:
        return json.loads(self.ipc_file.read_text(encoding="utf-8"))

    def test_ipc_json_lifecycle_and_disable_flag(self) -> None:
        w_off = self._make_widget(enable_ipc=False)
        self.assertIsNone(w_off._ipc_server)
        self.assertFalse(self.ipc_file.exists())
        w_off.shutdown()

        w = self._make_widget(enable_ipc=True)
        self.assertTrue(self.ipc_file.is_file())
        info = self._read_ipc_info()
        self.assertEqual(info["host"], "127.0.0.1")
        self.assertIsInstance(info["port"], int)
        self.assertGreater(info["port"], 0)
        self.assertEqual(len(info["token"]), 32)
        int(info["token"], 16)
        self.assertEqual(info["pid"], os.getpid())

        w.shutdown()
        self.assertFalse(self.ipc_file.exists())

    def test_auth_required_on_all_routes(self) -> None:
        w = self._make_widget(enable_ipc=True)
        info = self._read_ipc_info()
        host, port = info["host"], info["port"]

        for method, path, body in (
            ("GET", "/state", None),
            ("GET", "/art", None),
            ("POST", "/command", b'{"action": "toggle_play"}'),
        ):
            status, _, _ = _http_request(host, port, method, path, body=body)
            self.assertEqual(status, 401, (method, path))

            status, _, _ = _http_request(
                host,
                port,
                method,
                path,
                headers={"Authorization": "Bearer wrongtoken"},
                body=body,
            )
            self.assertEqual(status, 401, (method, path))

            status, _, _ = _http_request(
                host,
                port,
                method,
                path,
                headers={"Authorization": f"Basic {info['token']}"},
                body=body,
            )
            self.assertEqual(status, 401, (method, path))

        w.shutdown()

    def test_get_state_nonblocking_and_schema_complete(self) -> None:
        w = self._make_widget(enable_ipc=True)
        info = self._read_ipc_info()
        auth = {"Authorization": f"Bearer {info['token']}"}

        # Direct call on the main thread without pumping Qt proves /state never blocks on Qt.
        status, _, raw = _http_request(info["host"], info["port"], "GET", "/state", headers=auth)
        self.assertEqual(status, 200)
        state = json.loads(raw.decode("utf-8"))
        self.assertEqual(set(state.keys()), EXPECTED_STATE_KEYS)
        self.assertEqual(state["status"], "idle")
        self.assertEqual(state["track_index"], -1)
        self.assertEqual(state["track_count"], 0)
        self.assertFalse(state["has_art"])
        self.assertEqual(state["art_etag"], "")

        w.load_folder(str(self.music))
        fb = self.fakes[-1]
        fb.set_time(15_000)
        w._poll()

        status, _, raw = _http_request(info["host"], info["port"], "GET", "/state", headers=auth)
        self.assertEqual(status, 200)
        state = json.loads(raw.decode("utf-8"))
        self.assertEqual(state["status"], "paused")
        self.assertEqual(state["track"], self.tracks[0])
        self.assertEqual(state["folder"], str(self.music))
        self.assertEqual(state["position_ms"], 15_000)
        self.assertEqual(state["duration_ms"], 120_000)
        self.assertEqual(state["track_index"], 0)
        self.assertEqual(state["track_count"], 3)
        self.assertTrue(state["has_art"])
        self.assertTrue(len(state["art_etag"]) > 0)

    def test_get_art_404_idle_generated_png_and_folder_jpeg_with_etag(self) -> None:
        w = self._make_widget(enable_ipc=True)
        info = self._read_ipc_info()
        auth = {"Authorization": f"Bearer {info['token']}"}

        status, _, _ = _http_request(info["host"], info["port"], "GET", "/art", headers=auth)
        self.assertEqual(status, 404)

        w.load_folder(str(self.music))
        status, headers, data = _http_request(info["host"], info["port"], "GET", "/art", headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "image/png")
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        etag = headers["etag"]
        self.assertTrue(etag)

        status_304, _, body_304 = _http_request(
            info["host"],
            info["port"],
            "GET",
            "/art",
            headers={**auth, "If-None-Match": etag},
        )
        self.assertEqual(status_304, 304)
        self.assertEqual(body_304, b"")

        # Folder cover.jpg should be served as raw image/jpeg bytes.
        cover_bytes = make_jpeg_file(self.music / "cover.jpg")
        w.load_folder(str(self.music))
        status, headers, data = _http_request(info["host"], info["port"], "GET", "/art", headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "image/jpeg")
        self.assertEqual(data, cover_bytes)

    def test_post_commands_execute_on_qt_main_thread_and_update_state(self) -> None:
        w = self._make_widget(enable_ipc=True)
        w.load_folder(str(self.music))
        fb = self.fakes[-1]
        info = self._read_ipc_info()
        headers = {
            "Authorization": f"Bearer {info['token']}",
            "Content-Type": "application/json",
        }

        seen_threads: list[int] = []
        orig_exec = w._execute_ipc_command

        def _spy_exec(payload):
            seen_threads.append(threading.get_ident())
            return orig_exec(payload)

        def post(payload: dict) -> tuple[int, dict]:
            status, _, raw = _http_request_pumping_qt(
                info["host"],
                info["port"],
                "POST",
                "/command",
                headers=headers,
                body=json.dumps(payload).encode("utf-8"),
            )
            return status, json.loads(raw.decode("utf-8"))

        with mock.patch.object(w, "_execute_ipc_command", side_effect=_spy_exec):
            code, st = post({"action": "play"})
            self.assertEqual(code, 200)
            self.assertEqual(st["status"], "playing")
            self.assertTrue(w.playing)

            code, st = post({"action": "pause"})
            self.assertEqual(code, 200)
            self.assertEqual(st["status"], "paused")
            self.assertFalse(w.playing)

            code, st = post({"action": "toggle_play"})
            self.assertEqual(code, 200)
            self.assertEqual(st["status"], "playing")

            code, st = post({"action": "seek", "position_ms": 45_000})
            self.assertEqual(code, 200)
            self.assertEqual(st["position_ms"], 45_000)
            self.assertEqual(fb.get_time(), 45_000)

            code, st = post({"action": "seek_relative", "delta_ms": -10_000})
            self.assertEqual(code, 200)
            self.assertEqual(st["position_ms"], 35_000)

            code, st = post({"action": "next"})
            self.assertEqual(code, 200)
            self.assertEqual(st["track"], self.tracks[1])
            self.assertEqual(st["track_index"], 1)

            code, st = post({"action": "prev"})
            self.assertEqual(code, 200)
            self.assertEqual(st["track"], self.tracks[0])
            self.assertEqual(st["track_index"], 0)

            code, st = post({"action": "set_volume", "volume": 42})
            self.assertEqual(code, 200)
            self.assertEqual(st["volume"], 42)
            self.assertEqual(fb.volume, 42)

            code, st = post({"action": "set_shuffle", "enabled": True})
            self.assertEqual(code, 200)
            self.assertTrue(st["shuffle"])
            self.assertTrue(w.playlist.shuffle)

            code, st = post({"action": "set_loop_mode", "mode": "folder"})
            self.assertEqual(code, 200)
            self.assertEqual(st["loop_mode"], "folder")
            self.assertEqual(w.playlist.loop_mode, "folder")

            code, st = post({"action": "set_normalize_volume", "enabled": False})
            self.assertEqual(code, 200)
            self.assertFalse(st["normalize_volume"])

            code, st = post({"action": "set_target_lufs", "lufs": -12.0})
            self.assertEqual(code, 200)
            self.assertEqual(st["target_lufs"], -12.0)

            default_dir = self.tmp / "default_music"
            default_track = str(make_wav(default_dir / "01 default.wav"))
            w.config["default_folder"] = str(default_dir)
            code, st = post({"action": "play_default_folder"})
            self.assertEqual(code, 200)
            self.assertEqual(st["folder"], str(default_dir))
            self.assertEqual(st["track"], default_track)
            self.assertEqual(st["status"], "paused")

        main_tid = threading.main_thread().ident
        self.assertTrue(seen_threads)
        self.assertTrue(all(tid == main_tid for tid in seen_threads))

    def test_invalid_commands_and_timeout_responses(self) -> None:
        w = self._make_widget(enable_ipc=True)
        info = self._read_ipc_info()
        headers = {
            "Authorization": f"Bearer {info['token']}",
            "Content-Type": "application/json",
        }

        def post_raw(raw_body: bytes) -> tuple[int, dict]:
            status, _, raw = _http_request_pumping_qt(
                info["host"],
                info["port"],
                "POST",
                "/command",
                headers=headers,
                body=raw_body,
            )
            return status, json.loads(raw.decode("utf-8"))

        for bad_body in (
            b"not json",
            b"[]",
            json.dumps({"action": "nope"}).encode("utf-8"),
            json.dumps({"action": "set_loop_mode", "mode": "forever"}).encode("utf-8"),
            json.dumps({"action": "set_volume", "volume": "loud"}).encode("utf-8"),
            json.dumps({"action": "seek", "position_ms": True}).encode("utf-8"),
            json.dumps({"action": "set_shuffle", "enabled": "yes"}).encode("utf-8"),
            json.dumps({"action": "set_target_lufs"}).encode("utf-8"),
        ):
            status, data = post_raw(bad_body)
            self.assertEqual(status, 400, bad_body)
            self.assertIn("error", data)

        status, _, _ = _http_request(info["host"], info["port"], "GET", "/unknown", headers=headers)
        self.assertEqual(status, 404)

        # Without pumping Qt event loop, command dispatch times out cleanly with 504.
        with mock.patch.object(now_playing, "IPC_COMMAND_TIMEOUT_S", 0.1):
            status, _, raw = _http_request(
                info["host"],
                info["port"],
                "POST",
                "/command",
                headers=headers,
                body=json.dumps({"action": "toggle_play"}).encode("utf-8"),
            )
            self.assertEqual(status, 504)
            self.assertIn("error", json.loads(raw.decode("utf-8")))
            APP.processEvents()


if __name__ == "__main__":
    unittest.main()
