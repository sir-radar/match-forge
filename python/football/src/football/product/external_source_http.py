"""Bounded HTTPS reads for owner-supplied external source URLs."""

from __future__ import annotations

import errno
import http.client
import ipaddress
import re
import socket
import ssl
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from random import uniform
from time import monotonic, sleep
from urllib.parse import SplitResult, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from football.product.external_source_config import MAX_SAMPLE_BYTES

USER_AGENT = "MatchForgeExternalSources"
_TIMEOUT = 5
_MAX_REDIRECTS = 2
_MAX_REQUESTS = 18
# A robots Crawl-delay longer than this cannot be honoured within one bounded run.
MAX_CRAWL_DELAY_SECONDS = 60.0
_HOST = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
_REDIRECTS = {301, 302, 303, 307, 308}
_ALLOWED_TYPES = {
    "text/html",
    "application/xhtml+xml",
    "application/json",
    "text/csv",
    "text/xml",
    "application/xml",
    "application/rss+xml",
    "text/plain",
}


class SourceAccessError(OSError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class Page:
    url: str
    content_type: str
    body: str
    size: int
    requests: int
    raw: bytes = b""


def source_url(value: str) -> SplitResult:
    if len(value) > 1024 or "\\" in value or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise ValueError("Invalid website URL")
    url = urlsplit(value)
    if url.scheme != "https" or url.port not in {None, 443}:
        raise ValueError("Use an HTTPS URL on the default port")
    if not url.hostname or url.username or url.password or url.fragment:
        raise ValueError("Website URL must exclude credentials and fragments")
    if not _HOST.fullmatch(url.hostname):
        raise ValueError("Use a public DNS hostname")
    if url.hostname.endswith((".local", ".localhost", ".internal", ".test", ".invalid")):
        raise ValueError("Use a public DNS hostname")
    return url


def _addresses(host: str) -> tuple[str, ...]:
    # Resolve a single DNS answer set and reject mixed public and private answers.
    addresses = dict.fromkeys(
        str(item[4][0])
        for item in socket.getaddrinfo(
            host,
            443,
            type=socket.SOCK_STREAM,
        )
    )
    if not addresses or any(not _public(address) for address in addresses):
        raise SourceAccessError(
            "RESTRICTED_DESTINATION", "Website resolves outside the public internet"
        )
    return tuple(addresses)


def _public(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not (isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped)
    )


_MAX_ADDRESSES = 6
_CONNECT_TIMEOUT = 2
_TRANSIENT_STATUS = {408, 500, 502, 503, 504}
_TRANSIENT_ERRNOS = {
    errno.ECONNABORTED,
    errno.ECONNREFUSED,
    errno.ECONNRESET,
    errno.EHOSTUNREACH,
    errno.ENETDOWN,
    errno.ENETUNREACH,
    errno.ETIMEDOUT,
}


def _connect_order(addresses: tuple[str, ...]) -> tuple[str, ...]:
    """IPv4 first: a host without an IPv6 route must still reach dual-stack sites."""
    ipv4 = [item for item in addresses if ipaddress.ip_address(item).version == 4]
    ipv6 = [item for item in addresses if ipaddress.ip_address(item).version == 6]
    if ipv6 and len(ipv4) >= _MAX_ADDRESSES:
        return tuple(ipv4[: _MAX_ADDRESSES - 1] + ipv6[:1])
    return tuple(ipv4 + ipv6)[:_MAX_ADDRESSES]


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Connects only to the validated public addresses, trying each in turn."""

    def __init__(self, host: str, addresses: tuple[str, ...]) -> None:
        super().__init__(host, timeout=_TIMEOUT)
        self.addresses = _connect_order(addresses)

    def connect(self) -> None:
        failure: OSError = TimeoutError("Source connection deadline expired")
        deadline = monotonic() + _TIMEOUT
        context = ssl.create_default_context()
        for address in self.addresses:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            try:
                self.sock = self._connect_address(address, context, remaining)
                return
            except ssl.SSLCertVerificationError:
                raise
            except OSError as error:
                failure = error
        raise failure

    def _connect_address(
        self, address: str, context: ssl.SSLContext, remaining: float
    ) -> ssl.SSLSocket:
        deadline = monotonic() + remaining
        connection = socket.create_connection((address, 443), min(_CONNECT_TIMEOUT, remaining))
        try:
            connection.settimeout(min(_CONNECT_TIMEOUT, max(0.001, deadline - monotonic())))
            wrapped = context.wrap_socket(connection, server_hostname=self.host)
        except BaseException:
            connection.close()
            raise
        wrapped.settimeout(_TIMEOUT)
        return wrapped


def _request(
    url: SplitResult,
    extra_types: frozenset[str] = frozenset(),
    *,
    max_bytes: int = MAX_SAMPLE_BYTES,
) -> tuple[int, str, str, bytes]:
    host = url.hostname
    assert host is not None
    addresses = _addresses(host)
    target = url.path or "/"
    if url.query:
        target += "?" + url.query
    connection = _PinnedHTTPS(host, addresses)
    try:
        connection.request(
            "GET",
            target,
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
        )
        response = connection.getresponse()
        content_type = response.headers.get_content_type()
        if response.status != 200:
            return response.status, response.getheader("Location", ""), content_type, b""
        if content_type not in _ALLOWED_TYPES | extra_types:
            raise SourceAccessError(
                "UNSUPPORTED_CONTENT", "Source returned an unsupported content type"
            )
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise SourceAccessError("RESPONSE_LIMIT", f"Source response exceeds {max_bytes} bytes")
        return response.status, "", content_type, body
    finally:
        connection.close()


def _read(
    value: str,
    *,
    robots: bool = False,
    policy: RobotFileParser | None = None,
    request: Callable[[SplitResult], tuple[int, str, str, bytes]],
) -> Page:
    origin = source_url(value)
    url = origin
    for count in range(1, _MAX_REDIRECTS + 2):
        if policy and not policy.can_fetch(USER_AGENT, url.geturl()):
            raise SourceAccessError("ROBOTS_DENIED", "Source robots policy excludes this page")
        status, location, content_type, body = request(url)
        if status in _REDIRECTS and location:
            redirected = source_url(urljoin(url.geturl(), location))
            # RFC 9309 2.3.1.2: robots.txt redirects are followed, also to another
            # host (each hop is still pinned to public addresses by _request).
            if redirected.hostname != origin.hostname and not robots:
                raise SourceAccessError(
                    "REDIRECT_REVIEW",
                    "Another hostname requires a separate source review",
                )
            url = redirected
            continue
        # RFC 9309 2.3.1.3: an unavailable robots.txt (any 4xx but a rate limit) has no
        # rules. Its body (often an HTML or JSON error page) is not parsed as rules.
        if robots and 400 <= status < 500 and status != 429:
            return Page(url.geturl(), content_type, "", 0, count, b"")
        if status == 200:
            return Page(
                url.geturl(),
                content_type,
                body.decode("utf-8", errors="replace"),
                len(body),
                count,
                body,
            )
        raise _status_error(status)
    raise SourceAccessError("REDIRECT_LIMIT", "Source exceeded the redirect limit")


def _status_error(status: int) -> SourceAccessError:
    codes = {401: "AUTH_REQUIRED", 403: "ACCESS_DENIED", 429: "RATE_LIMITED", 402: "PAID_ONLY"}
    if status in _TRANSIENT_STATUS:
        codes[status] = "HTTP_TRANSIENT"
    return SourceAccessError(codes.get(status, "HTTP_ERROR"), f"Source returned HTTP {status}")


@contextmanager
def _transport() -> Iterator[None]:
    """Report any socket failure as a transport failure of the URL, not a crashed job.

    DNS, refused or unreachable hosts, resets, timeouts and TLS failures (such as
    a server that omits its intermediate certificate) all qualify.
    """
    try:
        yield
    except SourceAccessError:
        raise
    except (ssl.SSLError, OSError, http.client.HTTPException) as error:
        reason = str(error).splitlines()[0][:160] if str(error) else type(error).__name__
        raise SourceAccessError(
            "TRANSPORT_FAILED", f"Source did not return a valid HTTPS response ({reason})"
        ) from error


class SourceReader:
    """Reuse the robots review within a bounded inspection or collection run."""

    def __init__(
        self,
        base: str,
        extra_types: frozenset[str] = frozenset(),
        *,
        max_bytes: int = MAX_SAMPLE_BYTES,
        max_requests: int | None = None,
    ) -> None:
        # extra_types admits binary formats (such as PDF) for callers that parse them;
        # robots.txt is always read with the default text types.
        self.origin = source_url(base)
        self.extra_types = extra_types
        self.max_bytes = max_bytes
        self.max_requests = _MAX_REQUESTS if max_requests is None else max_requests
        self.requests = 0
        self.pages = 0
        self.bytes_read = 0
        self.policy: RobotFileParser | None = None
        self.last_request: float | None = None
        # A retry waits out the Crawl-delay too, like any other request.
        self.retry_pause = 0.0

    def __call__(self, value: str) -> Page:
        dest = source_url(value)
        if dest.hostname != self.origin.hostname:
            raise SourceAccessError(
                "RESTRICTED_DESTINATION", "Page is outside the approved hostname"
            )
        with _transport():
            policy = self._robots()
            self._pace(policy)
            before = self.requests
            try:
                page = self._record(
                    _read(
                        value,
                        policy=policy,
                        request=lambda url: self._fetch(
                            url, self.extra_types, max_bytes=self.max_bytes
                        ),
                    )
                )
            finally:
                # A failed request counts for the Crawl-delay as much as a page.
                self.last_request = monotonic()
            self.pages += 1
            return replace(page, requests=self.requests - before)

    def _pace(self, policy: RobotFileParser) -> None:
        """Wait out the origin's robots Crawl-delay since this reader's last page."""
        stated = policy.crawl_delay(USER_AGENT)
        if stated is None:
            return
        delay = float(stated)
        self.retry_pause = delay
        if delay > MAX_CRAWL_DELAY_SECONDS:
            raise SourceAccessError(
                "CRAWL_DELAY_TOO_LONG",
                f"robots.txt asks for {delay:g} s between requests; runs allow at most "
                f"{MAX_CRAWL_DELAY_SECONDS:g} s",
            )
        if self.last_request is not None:
            remaining = self.last_request + delay - monotonic()
            if remaining > 0:
                sleep(remaining)

    def allows(self, value: str) -> bool:
        """Whether the origin's robots policy lets this user agent read ``value``."""
        with _transport():
            return self._robots().can_fetch(USER_AGENT, value)

    def _robots(self) -> RobotFileParser:
        if self.policy is None:
            url = self.origin._replace(path="/robots.txt", query="").geturl()
            response = self._record(_read(url, robots=True, request=self._fetch))
            policy = RobotFileParser()
            # RFC 9309: a 4xx means no policy, and a served file is parsed as is.
            # A page that is not a robots file (such as an HTML "not found" page
            # returned with 200) has no records, so nothing is disallowed; a real
            # Disallow is still honoured whatever the content type.
            policy.parse(response.body.splitlines())
            self.policy = policy
        return self.policy

    def _record(self, page: Page) -> Page:
        self.bytes_read += page.size
        return page

    def _fetch(
        self,
        url: SplitResult,
        extra_types: frozenset[str] = frozenset(),
        *,
        max_bytes: int = MAX_SAMPLE_BYTES,
    ) -> tuple[int, str, str, bytes]:
        for attempt in range(2):
            if self.requests >= self.max_requests:
                raise SourceAccessError("REQUEST_LIMIT", "The source exceeded the request budget")
            self.requests += 1
            try:
                response = (
                    _request(url, extra_types)
                    if max_bytes == MAX_SAMPLE_BYTES
                    else _request(url, extra_types, max_bytes=max_bytes)
                )
            except OSError as error:
                if attempt or self.requests == self.max_requests or not _transient_socket(error):
                    raise
            else:
                if (
                    attempt
                    or self.requests == self.max_requests
                    or response[0] not in _TRANSIENT_STATUS
                ):
                    return response
            sleep(max(uniform(0.25, 0.5), min(self.retry_pause, MAX_CRAWL_DELAY_SECONDS)))
        raise AssertionError("Unreachable retry state")


def _transient_socket(error: OSError) -> bool:
    # A server that closes the connection without answering (http.client's
    # RemoteDisconnected) is a reset with no errno.
    return isinstance(error, TimeoutError | ConnectionResetError) or error.errno in (
        _TRANSIENT_ERRNOS | {socket.EAI_AGAIN}
    )
