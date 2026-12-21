"""Remote control over a unix socket, so you can bind global hotkeys:

    gsfx play airhorn      # from any terminal / your WM's keybinds
"""

from __future__ import annotations

import os
import re
import socket
import socketserver
import threading

from gsfx.config import SOCKET_PATH

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def is_running() -> bool:
    if not SOCKET_PATH.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            s.connect(str(SOCKET_PATH))
        return True
    except OSError:
        return False


def send(line: str, timeout: float = 90.0) -> str:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(SOCKET_PATH))
        s.sendall(line.encode() + b"\n")
        s.shutdown(socket.SHUT_WR)
        chunks = []
        while data := s.recv(65536):
            chunks.append(data)
    return b"".join(chunks).decode(errors="replace")


class Server:
    def __init__(self, handler):
        self.handler = handler  # str -> str
        self._srv = None

    def start(self) -> None:
        if SOCKET_PATH.exists():
            SOCKET_PATH.unlink()  # stale (caller checked is_running first)
        handler = self.handler

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                line = self.rfile.readline().decode(errors="replace").strip()
                try:
                    reply = handler(line)
                except Exception as e:
                    reply = f"error: {e}"
                self.wfile.write((reply or "").encode())

        class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        old_umask = os.umask(0o177)  # socket is created owner-only, no window for others
        try:
            self._srv = S(str(SOCKET_PATH), H)
        finally:
            os.umask(old_umask)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()
            try:
                SOCKET_PATH.unlink()
            except FileNotFoundError:
                pass
