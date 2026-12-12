"""A disposable MinIO server behind a relay that can slow down or drop uploads."""

from __future__ import annotations

import contextlib
import os
import secrets
import socket
import socketserver
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import pytest

IMAGE = os.environ.get(
    "MATCHFORGE_TEST_MINIO_IMAGE",
    "cgr.dev/chainguard/minio@sha256:8f5871e8b468f4495c6c25abd7823e8b41dd8e74eb3c6befc0447a22bcb24ad5",
)
BUCKET = "matchforge-test-backups"


class Relay(socketserver.ThreadingTCPServer):
    """Reached as ``localhost.``: Go sends neither ``localhost`` nor 127.0.0.1 to a proxy."""

    daemon_threads = True

    def __init__(self, upstream: tuple[str, int]) -> None:
        self.upstream, self.bytes_per_second, self.dropping = upstream, 0, False
        self.turn = threading.Lock()
        super().__init__(("127.0.0.1", 0), _Forward)


class _Forward(socketserver.BaseRequestHandler):
    server: Relay

    def handle(self) -> None:
        with contextlib.suppress(OSError), socket.create_connection(self.server.upstream) as up:
            back = threading.Thread(target=self.copy, args=(up, self.request, False), daemon=True)
            back.start()
            self.copy(self.request, up, True)
            back.join()

    def copy(self, source: socket.socket, sink: socket.socket, upload: bool) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(64 * 1024):
                if self.server.dropping:
                    break
                if upload and self.server.bytes_per_second:
                    with self.server.turn:  # All connections share the limit.
                        time.sleep(len(data) / self.server.bytes_per_second)
                sink.sendall(data)
        with contextlib.suppress(OSError):
            sink.shutdown(socket.SHUT_RDWR)


@dataclass
class ObjectStoreServer:
    container: str
    port: int
    relay: Relay
    key: str
    secret: str = field(repr=False)

    @property
    def endpoint(self) -> str:
        return f"http://localhost.:{self.relay.server_address[1]}"

    def request(self, method: str, path: str, body: Path | None = None) -> bytes:
        """One signed request, sent past the relay. The secret stays out of the arguments."""
        upload = ["--upload-file", str(body)] if body else ["--request", method]
        result = subprocess.run(
            ["curl", "--silent", "--fail", "--show-error", "--config", "-", *upload]
            + ["--aws-sigv4", "aws:amz:us-east-1:s3", f"http://127.0.0.1:{self.port}/{path}"],
            input=f'user = "{self.key}:{self.secret}"\n'.encode(),
            capture_output=True,
            timeout=60,
        )
        if result.returncode:
            raise AssertionError(result.stderr.decode())
        return result.stdout

    def objects(self, prefix: str) -> dict[str, int]:
        """Object sizes under a prefix, read from the server's own listing."""
        from xml.etree import ElementTree

        listing = self.request("GET", f"{BUCKET}?list-type=2&prefix={prefix}".replace("/", "%2F"))
        space = "{http://s3.amazonaws.com/doc/2006-03-01/}"
        return {
            item.findtext(f"{space}Key", ""): int(item.findtext(f"{space}Size", "0"))
            for item in ElementTree.fromstring(listing).iter(f"{space}Contents")
        }


@contextlib.contextmanager
def object_store() -> Iterator[ObjectStoreServer]:
    pulled = subprocess.run(["docker", "pull", "-q", IMAGE], capture_output=True, timeout=300)
    if pulled.returncode:
        pytest.skip("the MinIO test image is not available")
    container = "matchforge-minio-test-" + uuid4().hex
    key, secret = "test" + secrets.token_hex(8), secrets.token_hex(20)
    environment = {**os.environ, "MINIO_ROOT_USER": key, "MINIO_ROOT_PASSWORD": secret}
    try:
        subprocess.run(
            ["docker", "run", "--detach", "--rm", "--name", container]
            + ["--publish", "127.0.0.1::9000", "--env", "MINIO_ROOT_USER"]
            + ["--env", "MINIO_ROOT_PASSWORD", "--tmpfs", "/data:rw,mode=1777,size=512m"]
            + [IMAGE, "server", "/data"],
            env=environment,
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=60,
        )
        published = subprocess.check_output(["docker", "port", container, "9000"], text=True)
        port = int(published.splitlines()[0].rpartition(":")[2])
        relay = Relay(("127.0.0.1", port))
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        server = ObjectStoreServer(container, port, relay, key, secret)
        deadline = time.monotonic() + 30
        while True:
            try:
                server.request("PUT", BUCKET)
                break
            except AssertionError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.3)
        try:
            yield server
        finally:
            relay.shutdown()
            relay.server_close()
    finally:
        subprocess.run(["docker", "rm", "--force", container], capture_output=True, timeout=60)
