"""Count the bytes Restic really sends to object storage.

Restic reports how much of the backup it has read, not how much it uploaded after
deduplication and compression. The worker points Restic's HTTP proxy at this relay,
which accepts only the configured endpoint. TLS stays end to end between Restic and the
endpoint: the relay sees ciphertext and forwards it unchanged.
"""

from __future__ import annotations

import contextlib
import socket
import socketserver
import threading
from collections.abc import Iterator
from urllib.parse import urlsplit

_HEAD_LIMIT = 64 * 1024
_CHUNK = 256 * 1024


class UploadMeter(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, endpoint: str) -> None:
        parts = urlsplit(endpoint)
        assert parts.hostname is not None
        self.target = (parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
        self._mutex = threading.Lock()
        self._sent = 0
        super().__init__(("127.0.0.1", 0), _Relay)

    @property
    def sent(self) -> int:
        with self._mutex:
            return self._sent

    def count(self, size: int) -> None:
        with self._mutex:
            self._sent += size

    @property
    def environment(self) -> dict[str, str]:
        url = f"http://127.0.0.1:{self.server_address[1]}"
        return {"HTTPS_PROXY": url, "HTTP_PROXY": url, "NO_PROXY": ""}

    @contextlib.contextmanager
    def running(self) -> Iterator[UploadMeter]:
        thread = threading.Thread(target=self.serve_forever, daemon=True)
        thread.start()
        try:
            yield self
        finally:
            self.shutdown()
            self.server_close()


class _Relay(socketserver.BaseRequestHandler):
    server: UploadMeter

    def handle(self) -> None:
        client: socket.socket = self.request
        head = b""
        while b"\r\n\r\n" not in head:
            data = client.recv(_CHUNK)
            if not data or len(head) > _HEAD_LIMIT:
                return
            head += data
        method, _, rest = head.partition(b" ")
        requested = rest.partition(b" ")[0].decode("ascii", "replace")
        parts = urlsplit(f"//{requested}" if method == b"CONNECT" else requested)
        if (parts.hostname, parts.port or self.server.target[1]) != self.server.target:
            client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        try:
            upstream = socket.create_connection(self.server.target, timeout=30)
        except OSError:
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        with upstream:
            upstream.settimeout(None)
            if method == b"CONNECT":
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                pending = head.partition(b"\r\n\r\n")[2]
            else:
                pending = head
            if pending:
                upstream.sendall(pending)
                self.server.count(len(pending))
            back = threading.Thread(target=_pipe, args=(upstream, client, None), daemon=True)
            back.start()
            _pipe(client, upstream, self.server)
            back.join()


def _pipe(source: socket.socket, sink: socket.socket, meter: UploadMeter | None) -> None:
    with contextlib.suppress(OSError):
        while data := source.recv(_CHUNK):
            sink.sendall(data)
            if meter is not None:
                meter.count(len(data))
    with contextlib.suppress(OSError):
        sink.shutdown(socket.SHUT_WR)
