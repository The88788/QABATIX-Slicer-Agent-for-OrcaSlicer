"""HTTP API агента (v1). Стоит за Caddy (HTTPS); сам слушает обычный HTTP внутри сети Docker."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .config import Config
from .errors import JobError, QueueFull, TooLarge
from .jobs import JobParams, JobStore
from .profiles import ProfileError, ProfileLibrary

log = logging.getLogger("qabatix_slicer")

_JOB = re.compile(r"^/v1/jobs/([0-9a-f]{32})(/file)?$")
_PREVIEW = re.compile(r"^/v1/jobs/([0-9a-f]{32})/plates/(\d{1,3})(/top)?\.png$")
_SOCKET_TIMEOUT = 120


class _Reject(Exception):
    def __init__(self, status: int, message: str, headers: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.headers = headers or {}


class _Counting:
    """Чтение тела запроса с учётом прочитанного (для дочитывания после отказа)."""

    def __init__(self, handler) -> None:
        self.handler = handler
        handler._body_consumed = 0

    def read(self, n: int) -> bytes:
        data = self.handler.rfile.read(n)
        self.handler._body_consumed += len(data)
        return data


def make_server(cfg: Config, store: JobStore, profiles: ProfileLibrary, slicer_version: str) -> ThreadingHTTPServer:
    key_hash = bytes.fromhex(cfg.api_key_sha256)

    class Handler(BaseHTTPRequestHandler):
        server_version = "qabatix-slicer"
        sys_version = ""
        protocol_version = "HTTP/1.1"
        timeout = _SOCKET_TIMEOUT

        # --- ответы ---

        def _send_json(self, status: int, data: dict, headers: dict | None = None) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if self.close_connection:
                self.send_header("Connection", "close")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status: int, message: str, headers: dict | None = None) -> None:
            self._send_json(status, {"error": message}, headers)

        def log_message(self, fmt, *args):  # noqa: A003 — без ключей и без IP-адресов в журнале
            log.debug("HTTP %s", fmt % args)

        # --- общий разбор ---

        def _authorized(self) -> bool:
            header = self.headers.get("Authorization", "")
            if not header.startswith("Bearer "):
                return False
            given = hashlib.sha256(header[7:].strip().encode("utf-8")).digest()
            return hmac.compare_digest(given, key_hash)

        def _route(self, method: str) -> None:
            self._body_consumed = 0  # соединение может нести несколько запросов подряд
            url = urlsplit(self.path)
            path, query = url.path, parse_qs(url.query, keep_blank_values=True)
            try:
                if path == "/health" and method == "GET":
                    return self._send_json(200, {"ok": True})
                if not path.startswith("/v1/"):
                    raise _Reject(404, "Не найдено.")
                if not self._authorized():
                    raise _Reject(401, "Неверный ключ агента нарезки.", {"WWW-Authenticate": "Bearer"})
                if path == "/v1/info" and method == "GET":
                    return self._send_json(200, {"agent": __version__, "slicer": slicer_version,
                                                 "queue": store.queue_size(), "profiles": profiles.counts(),
                                                 "limits": {"max_queue": cfg.max_queue, "workers": cfg.workers,
                                                            "auto_workers": cfg.auto_workers,
                                                            "inspect_lane": cfg.inspect_lane}})
                if path == "/v1/profiles" and method == "GET":
                    machine = (query.get("machine") or [""])[0]
                    if not machine:
                        return self._send_json(200, {"machines": profiles.machines()})
                    try:
                        return self._send_json(200, profiles.for_machine(machine))
                    except ProfileError as e:
                        raise _Reject(404, str(e)) from None
                if path == "/v1/jobs" and method == "POST":
                    return self._create(query)
                if path == "/v1/inspect" and method == "POST":
                    return self._create(query, kind="inspect")
                pm = _PREVIEW.match(path)
                if pm and method == "GET":
                    return self._send_preview(pm.group(1), int(pm.group(2)), "top" if pm.group(3) else "plate")
                m = _JOB.match(path)
                if m and method == "GET" and not m.group(2):
                    rec = store.get(m.group(1))
                    if rec is None:
                        raise _Reject(404, "Задание не найдено (удалено или истёк срок хранения).")
                    return self._send_json(200, rec)
                if m and method == "GET" and m.group(2):
                    return self._send_file(m.group(1))
                if m and method == "DELETE" and not m.group(2):
                    try:
                        if not store.delete(m.group(1)):
                            raise _Reject(404, "Задание не найдено.")
                    except JobError as e:
                        raise _Reject(409, str(e)) from None
                    return self._send_json(200, {"ok": True})
                raise _Reject(404, "Не найдено.")
            except _Reject as e:
                if method == "POST":
                    self._drain()
                self._error(e.status, str(e), e.headers)

        def _drain(self) -> None:
            """Дочитать непринятое тело, чтобы клиент получил ответ, а не обрыв соединения.
            Остаток больше лимита не читаем — соединение закрывается."""
            self.close_connection = True
            raw = self.headers.get("Content-Length") or ""
            if not raw.isdigit() or self.headers.get("Transfer-Encoding"):
                return
            left = int(raw) - getattr(self, "_body_consumed", 0)
            if left > cfg.max_input_bytes + 1024 * 1024:
                return
            try:
                while left > 0:
                    chunk = self.rfile.read(min(1024 * 1024, left))
                    if not chunk:
                        break
                    left -= len(chunk)
            except OSError:
                pass

        def _params(self, query: dict) -> JobParams:
            def one(name: str) -> str:
                values = query.get(name) or [""]
                if not values[0].strip():
                    raise _Reject(400, f"Не указан параметр {name}.")
                return values[0].strip()

            machine, process = one("machine"), one("process")
            filaments = [f.strip() for f in query.get("filament", []) if f.strip()]
            plate_raw = (query.get("plate") or ["0"])[0].strip() or "0"
            if not plate_raw.isdigit() or len(plate_raw) > 3:
                raise _Reject(400, "Параметр plate: 0 — все столы или номер стола.")
            objects = []
            for raw in query.get("objects", []):
                for part in raw.split(","):
                    part = part.strip()
                    if not part:
                        continue
                    if not part.isdigit() or len(part) > 9:
                        raise _Reject(400, "Параметр objects: номера моделей (id из просмотра файла) через запятую.")
                    objects.append(int(part))
            if len(objects) > 1000:
                raise _Reject(400, "Параметр objects: слишком много моделей.")
            overrides = {k[len("override."):]: v[0] for k, v in query.items() if k.startswith("override.") and len(k) > 9}
            return JobParams(machine=machine, process=process, filaments=filaments, plate=int(plate_raw),
                             overrides=overrides, objects=objects)

        def _create(self, query: dict, kind: str = "slice") -> None:
            params = self._params(query) if kind == "slice" else None
            length_raw = self.headers.get("Content-Length")
            if self.headers.get("Transfer-Encoding") or not (length_raw or "").isdigit():
                raise _Reject(411, "Нужен заголовок Content-Length; потоковая передача не поддерживается.")
            length = int(length_raw)
            if length == 0:
                raise _Reject(400, "Файл не передан.")
            if length > cfg.max_input_bytes:
                raise _Reject(413, f"Файл больше {cfg.max_input_mb} МБ (max_input_mb).")
            try:
                job = store.create(params, _Counting(self), length, sha256=self.headers.get("X-File-Sha256"),
                                   idempotency_key=self.headers.get("Idempotency-Key"), kind=kind)
            except TooLarge as e:
                raise _Reject(413, str(e)) from None
            except JobError as e:
                raise _Reject(400, str(e)) from None
            except QueueFull as e:
                raise _Reject(503, str(e), {"Retry-After": "60"}) from None
            self._send_json(202, job)

        def _send_preview(self, job_id: str, plate: int, which: str) -> None:
            rec = store.get(job_id)
            if rec is None:
                raise _Reject(404, "Задание не найдено.")
            if rec["status"] in ("queued", "slicing"):
                raise _Reject(409, "Задание ещё не готово.")
            data = store.preview(job_id, plate, which)
            if data is None:
                raise _Reject(404, f"Картинки стола {plate} нет.")
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            self.wfile.write(data)

        def _send_file(self, job_id: str) -> None:
            rec = store.get(job_id)
            if rec is None:
                raise _Reject(404, "Задание не найдено.")
            path = store.result_path(job_id)
            if path is None:
                raise _Reject(409, "Задание ещё не готово." if rec["status"] in ("queued", "slicing") else "У задания нет результата.")
            size = path.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", 'attachment; filename="result.gcode.3mf"')
            self.end_headers()
            with open(path, "rb") as fh:
                while chunk := fh.read(1024 * 1024):
                    self.wfile.write(chunk)

        def do_GET(self):  # noqa: N802
            self._route("GET")

        def do_POST(self):  # noqa: N802
            self._route("POST")

        def do_DELETE(self):  # noqa: N802
            self._route("DELETE")

        def do_PUT(self):  # noqa: N802
            self.close_connection = True
            self._error(HTTPStatus.METHOD_NOT_ALLOWED, "Метод не поддерживается.")

    server = ThreadingHTTPServer((cfg.listen_host, cfg.listen_port), Handler)
    server.daemon_threads = True
    return server
