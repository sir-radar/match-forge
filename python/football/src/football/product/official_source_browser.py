"""Bounded headless rendering for publisher pages that load matches in the browser.

Many publisher fixture pages ship an empty shell and fetch matches from an API
after load. ``render`` opens such a page once in headless Chromium and returns
what the page produced: every JSON response it received (with the request that
asked for it) and the rendered HTML. Inspection then prefers replaying a
captured API directly over plain HTTP, so most scopes never need the browser
again; only APIs that cannot be replayed (for example GraphQL POST requests)
are acquired by rendering.

Limits keep one host safe while other jobs run:

* one browser at a time, host-wide (an exclusive file lock; a caller that
  cannot get it in time gets ``BROWSER_BUSY`` and the scope backs off);
* a capped JavaScript heap, no images, media, fonts or stylesheets, no service
  workers, a navigation timeout and a short settle time;
* at most ``MAX_DOCUMENTS`` responses of at most ``MAX_SAMPLE_BYTES`` each;
* robots.txt is honoured for the page, and every request must be HTTPS to a
  host that resolves only to public addresses.
"""

from __future__ import annotations

import fcntl
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from football.product import external_source_http as http
from football.product.external_source_config import MAX_SAMPLE_BYTES
from football.product.external_source_http import SourceAccessError, SourceReader

MAX_DOCUMENTS = 40
# Scripts are kept only for their team directories (id -> name), bounded.
MAX_SCRIPTS = 12
MAX_SCRIPT_BYTES = 1_000_000
NAVIGATION_TIMEOUT_MS = 30_000
NETWORK_IDLE_MS = 15_000
SETTLE_MS = 3_000
LOCK_WAIT_SECONDS = 180.0
LOCK_PATH = Path(tempfile.gettempdir()) / "matchforge-official-browser.lock"
_BLOCKED_TYPES = {"image", "media", "font", "stylesheet", "manifest", "other"}
_LAUNCH_ARGS = [
    "--js-flags=--max-old-space-size=256",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--disable-extensions",
    "--no-first-run",
    "--mute-audio",
]


@dataclass(frozen=True)
class Document:
    """One thing a rendered page produced: a JSON response or the rendered HTML."""

    url: str
    method: str  # GET or POST for a response, RENDER for the page's HTML, SCRIPT for a script
    content_type: str
    raw: bytes


@contextmanager
def _exclusive(path: Path, wait: float) -> Iterator[None]:
    """Hold the host-wide browser lock, or raise BROWSER_BUSY after ``wait`` seconds."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise SourceAccessError(
                        "BROWSER_BUSY", "Another page is being rendered; retried later"
                    ) from None
                time.sleep(1)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        os.close(handle)


class _PublicHosts:
    """Caches whether a host resolves only to public addresses."""

    def __init__(self) -> None:
        self.allowed: dict[str, bool] = {}

    def __call__(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            return False
        host = parts.hostname.lower()
        if host not in self.allowed:
            try:
                http._addresses(host)
                self.allowed[host] = True
            except (SourceAccessError, OSError, ValueError):
                self.allowed[host] = False
        return self.allowed[host]


def _json_type(content_type: str, body: bytes) -> bool:
    return "json" in content_type or (
        content_type.startswith("text/") and body.lstrip()[:1] in {b"{", b"["}
    )


class _Capture:
    """Route filter and response recorder for one rendered page."""

    def __init__(self) -> None:
        self.public = _PublicHosts()
        self.documents: list[Document] = []
        self.scripts = 0

    def route(self, handle: Any) -> None:
        request = handle.request
        if request.resource_type in _BLOCKED_TYPES or not self.public(request.url):
            handle.abort()
        else:
            handle.continue_()

    def response(self, item: Any) -> None:
        from playwright.sync_api import Error as PlaywrightError

        if len(self.documents) >= MAX_DOCUMENTS or item.status != 200:
            return
        if item.request.resource_type == "script":
            self.script(item)
            return
        content_type = (item.headers.get("content-type") or "").split(";")[0].strip().lower()
        if "json" not in content_type and not content_type.startswith("text/plain"):
            return
        try:
            body = item.body()
        except PlaywrightError:
            return
        if len(body) <= MAX_SAMPLE_BYTES and _json_type(content_type, body):
            self.documents.append(Document(item.url, item.request.method, "application/json", body))

    def script(self, item: Any) -> None:
        """Keep a script that may map team ids to names; nothing in it is executed here."""
        from playwright.sync_api import Error as PlaywrightError

        if self.scripts >= MAX_SCRIPTS:
            return
        try:
            body = item.body()
        except PlaywrightError:
            return
        if len(body) <= MAX_SCRIPT_BYTES and b'case"' in body:
            self.scripts += 1
            self.documents.append(Document(item.url, "SCRIPT", "application/javascript", body))


def _load(page: Any, url: str) -> bytes:
    from playwright.sync_api import Error as PlaywrightError

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
    except PlaywrightError as error:
        raise SourceAccessError("TRANSPORT_FAILED", f"Page did not load: {error}") from error
    # Pages that poll never go idle; what arrived so far is kept.
    with suppress(PlaywrightError):
        page.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_MS)
    page.wait_for_timeout(SETTLE_MS)
    return cast(bytes, page.content().encode()[:MAX_SAMPLE_BYTES])


def render(
    url: str, *, lock_path: Path = LOCK_PATH, wait: float = LOCK_WAIT_SECONDS
) -> list[Document]:
    """Render ``url`` once and return its JSON responses, then its rendered HTML."""
    if not SourceReader(url)._robots().can_fetch(http.USER_AGENT, url):
        raise SourceAccessError("ROBOTS_DENIED", "robots.txt disallows this page")
    capture = _Capture()
    if not capture.public(url):
        raise SourceAccessError("RESTRICTED_DESTINATION", "Page is outside the public internet")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with _exclusive(lock_path, wait), sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True, args=_LAUNCH_ARGS)
        except PlaywrightError as error:
            raise SourceAccessError(
                "BROWSER_UNAVAILABLE", f"Chromium did not start: {error}"
            ) from error
        try:
            context = browser.new_context(user_agent=http.USER_AGENT, service_workers="block")
            page = context.new_page()
            page.route("**/*", capture.route)
            page.on("response", capture.response)
            html = _load(page, url)
            capture.documents.append(Document(page.url, "RENDER", "text/html", html))
        finally:
            browser.close()
    return capture.documents
