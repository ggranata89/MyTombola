"""Server HTTP + SSE (Server-Sent Events) per la webapp Tombola.

Zero dipendenze esterne: usa solo la libreria standard di Python 3.
Avvio:
    python3 server.py [--host 0.0.0.0] [--port 8000]
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import queue
import signal
import socket
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from game import TombolaGame
from smorfia import SMORFIA

STATIC_DIR = Path(__file__).resolve().parent / "static"


class TombolaHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], handler_class: type[BaseHTTPRequestHandler], game: TombolaGame) -> None:
        super().__init__(server_address, handler_class)
        self.game = game


class TombolaRequestHandler(BaseHTTPRequestHandler):
    server: TombolaHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Log compatto per non inondare la console con gli heartbeat o gli healthcheck
        if args and ("/api/board/heartbeat" in str(args[0]) or "/healthz" in str(args[0])):
            return
        super().log_message(format, *args)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _send_json(self, data: dict[str, Any], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = int(length_raw)
        except ValueError:
            return {}
        if length <= 0 or length > 65536:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _serve_static(self, rel_path: str) -> None:
        if rel_path in ("", "/"):
            rel_path = "index.html"
        else:
            rel_path = rel_path.lstrip("/")

        target = (STATIC_DIR / rel_path).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File non trovato")
            return

        content_type, _ = mimetypes.guess_type(str(target))
        if not content_type:
            content_type = "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type = f"{content_type}; charset=utf-8"

        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _handle_sse(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        sub_queue = self.server.game.subscribe()
        try:
            # Inviamo immediatamente lo snapshot iniziale
            init_payload = json.dumps(
                {"type": "init", "data": self.server.game.get_public_state()},
                ensure_ascii=False,
            )
            self.wfile.write(f"event: init\ndata: {init_payload}\n\n".encode("utf-8"))
            self.wfile.flush()

            while True:
                try:
                    msg = sub_queue.get(timeout=15.0)
                    serialized = json.dumps(msg, ensure_ascii=False)
                    chunk = f"id: {msg['seq']}\nevent: {msg['type']}\ndata: {serialized}\n\n".encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()
                except queue.Empty:
                    # Commento keep-alive SSE
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.server.game.unsubscribe(sub_queue)

    # ------------------------------------------------------------------
    # Routing HEAD / GET / POST
    # ------------------------------------------------------------------
    def do_HEAD(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/healthz", "/"):
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/healthz":
            self._send_json({"ok": True, "status": "healthy"})
            return

        if path == "/api/state":
            self._send_json({"ok": True, "state": self.server.game.get_public_state()})
            return

        if path == "/api/smorfia":
            self._send_json({"ok": True, "smorfia": SMORFIA})
            return

        if path == "/api/events":
            self._handle_sse()
            return

        if path == "/api/player/me":
            token = (query.get("token") or [""])[0] or self.headers.get("X-Player-Token", "")
            res = self.server.game.get_player(token)
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.NOT_FOUND
            self._send_json(res, status=status)
            return

        self._serve_static(path)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()
        game = self.server.game

        # --- Tabellone ---
        if path == "/api/board/claim":
            res = game.claim_board(
                holder_name=str(body.get("name", "Banditore")),
                existing_token=body.get("board_token"),
            )
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT
            self._send_json(res, status=status)
            return

        if path == "/api/board/heartbeat":
            token = body.get("board_token") or self.headers.get("X-Board-Token", "")
            res = game.heartbeat_board(str(token))
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.UNAUTHORIZED
            self._send_json(res, status=status)
            return

        if path == "/api/board/release":
            token = body.get("board_token") or self.headers.get("X-Board-Token", "")
            res = game.release_board(str(token))
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.UNAUTHORIZED
            self._send_json(res, status=status)
            return

        if path == "/api/board/draw":
            token = body.get("board_token") or self.headers.get("X-Board-Token", "")
            res = game.draw_number(str(token))
            if res.get("ok"):
                status = HTTPStatus.OK
            elif res.get("code") == "BOARD_UNAUTHORIZED":
                status = HTTPStatus.UNAUTHORIZED
            else:
                status = HTTPStatus.BAD_REQUEST
            self._send_json(res, status=status)
            return

        if path == "/api/board/settings":
            token = body.get("board_token") or self.headers.get("X-Board-Token", "")
            res = game.update_settings(
                board_token=str(token),
                speed_preset=body.get("speed_preset"),
                animation_ms=body.get("animation_ms"),
                auto_interval_ms=body.get("auto_interval_ms"),
                auto_running=body.get("auto_running"),
                card_price=body.get("card_price"),
                board_participates=body.get("board_participates"),
            )
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.UNAUTHORIZED
            self._send_json(res, status=status)
            return

        if path == "/api/board/reset":
            token = body.get("board_token") or self.headers.get("X-Board-Token", "")
            clear_cards = bool(body.get("clear_cards", True))
            res = game.reset_game(str(token), clear_cards=clear_cards)
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.UNAUTHORIZED
            self._send_json(res, status=status)
            return

        # --- Giocatori ---
        if path == "/api/player/join":
            res = game.join_player(
                name=str(body.get("name", "")),
                existing_token=body.get("player_token"),
            )
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
            self._send_json(res, status=status)
            return

        if path == "/api/player/reroll":
            token = body.get("player_token") or self.headers.get("X-Player-Token", "")
            res = game.reroll_preview_card(str(token))
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
            self._send_json(res, status=status)
            return

        if path == "/api/player/buy-card":
            token = body.get("player_token") or self.headers.get("X-Player-Token", "")
            res = game.buy_card(str(token))
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
            self._send_json(res, status=status)
            return

        if path == "/api/player/mark":
            token = body.get("player_token") or self.headers.get("X-Player-Token", "")
            try:
                num = int(body.get("number", 0))
            except (TypeError, ValueError):
                self._send_json({"ok": False, "error": "Numero non valido."}, status=HTTPStatus.BAD_REQUEST)
                return
            res = game.toggle_mark(str(token), str(body.get("card_id", "")), num)
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
            self._send_json(res, status=status)
            return

        if path == "/api/player/leave":
            token = body.get("player_token") or self.headers.get("X-Player-Token", "")
            res = game.leave_player(str(token))
            self._send_json(res, status=HTTPStatus.OK)
            return

        self._send_json({"ok": False, "error": "Endpoint non trovato."}, status=HTTPStatus.NOT_FOUND)


def _get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def create_server(host: str = "0.0.0.0", port: int = 8000, game: TombolaGame | None = None) -> TombolaHTTPServer:
    return TombolaHTTPServer((host, port), TombolaRequestHandler, game or TombolaGame())


def main() -> None:
    default_port = int(os.environ.get("PORT") or os.environ.get("TOMBOLA_PORT") or "8000")
    parser = argparse.ArgumentParser(description="Avvia la webapp Tombola")
    parser.add_argument("--host", default=os.environ.get("TOMBOLA_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=default_port)
    args = parser.parse_args()

    srv = create_server(args.host, args.port)

    def _handle_sigterm(_signum: int, _frame: Any) -> None:
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_sigterm)

    local_ip = _get_local_ip()
    print("=" * 56)
    print("  TOMBOLA WEBAPP — Server avviato!")
    print(f"  Locale:  http://localhost:{args.port}")
    if local_ip != "127.0.0.1":
        print(f"  Rete LAN: http://{local_ip}:{args.port}")
    print("  Premi Ctrl+C per fermare il server.")
    print("=" * 56)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nChiusura server Tombola...")
    finally:
        srv.game.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()
