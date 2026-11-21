"""GitHub API access with repository-scoped, short-lived App credentials."""

from __future__ import annotations

import base64
import json
import os
import random
import re
import stat
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from scripts.pr_assessment import REPOSITORY, clock

API = "https://api.github.com"
REPO = f"/repos/{REPOSITORY}"
READ = {
    "actions": "read",
    "checks": "read",
    "contents": "read",
    "issues": "read",
    "pull_requests": "read",
}
ISSUES = {"issues": "write"}
CHECKS = {"checks": "write"}
MERGE = {"contents": "write", "pull_requests": "write"}
AUTHORITY_PERMISSIONS = {
    "checks": "write",
    "contents": "read",
    "issues": "read",
    "metadata": "read",
    "pull_requests": "read",
}


RETRYABLE = frozenset({429, 500, 502, 503, 504})
GET_ATTEMPTS = 4
REQUEST_TIMEOUT = 15
FETCH_BUDGET = 180
FETCH_ATTEMPTS = 3
# Injected by tests; production waits with full jitter so retries never align.
sleep = time.sleep
jitter = random.uniform


def operation(method: str, path: str) -> str:
    """A log-safe route: no query, IDs or SHAs, and never a token."""
    route = path.split("?", 1)[0].removeprefix(REPO)
    route = re.sub(r"[0-9a-f]{40}", "{sha}", route)
    route = re.sub(r"/\d+(?=/|$)", "/{n}", route)
    return f"{method} {route or '/'}"


def safe_text(value: Any, limit: int = 120) -> str:
    text = re.sub(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+", "REDACTED", str(value))
    return re.sub(r"[^A-Za-z0-9 _.,:;'()/#{}-]", " ", text).strip()[:limit]


class GitHubError(RuntimeError):
    def __init__(
        self,
        method: str,
        status: int,
        detail: str = "",
        *,
        route: str = "",
        attempts: int = 1,
        elapsed: float = 0.0,
        cause: str = "",
    ) -> None:
        super().__init__(f"GitHub {method} returned {status}" + (f": {detail}" if detail else ""))
        self.status, self.detail = status, detail
        self.route = route or method
        self.attempts, self.elapsed, self.cause = attempts, elapsed, cause

    @property
    def uncertain(self) -> bool:
        """A mutation may have been applied although no response confirmed it."""
        return self.status == 0 or self.status >= 500

    def summary(self) -> str:
        cause = f"{self.cause}, " if self.cause else ""
        detail = f" {safe_text(self.detail, 80)}" if self.status and self.detail else ""
        return (
            f"GitHub {self.route} HTTP {self.status}{detail} "
            f"({cause}{self.attempts} attempt{'s' * (self.attempts != 1)}, {self.elapsed:.1f}s)"
        )


class FetchError(subprocess.SubprocessError):
    """A classified, sanitized Git fetch failure; stderr itself is never kept."""

    def __init__(self, cause: str, code: int | None, attempts: int, elapsed: float) -> None:
        super().__init__(cause)
        self.cause, self.code, self.attempts, self.elapsed = cause, code, attempts, elapsed

    @property
    def transient(self) -> bool:
        return self.cause in TRANSIENT_FETCH

    def summary(self) -> str:
        code = "timeout" if self.code is None else f"exit {self.code}"
        return (
            f"Git fetch {self.cause} ({code}, {self.attempts} "
            f"attempt{'s' * (self.attempts != 1)}, {self.elapsed:.1f}s)"
        )


TRANSIENT_FETCH = frozenset({"connect timeout", "connection failed", "stalled transfer", "timeout"})


def classify_fetch(stderr: str) -> str:
    text = stderr.lower()
    if "failed to connect" in text or "couldn't connect" in text or "timed out" in text:
        return "connect timeout" if "after" in text or "timed out" in text else "connection failed"
    if "could not resolve host" in text or "connection reset" in text or "ssl" in text:
        return "connection failed"
    if any(sign in text for sign in ("early eof", "rpc failed", "low speed", "disconnect")):
        return "stalled transfer"
    if "authentication failed" in text or "403" in text or "401" in text:
        return "authentication"
    if "couldn't find remote ref" in text or "not our ref" in text:
        return "missing ref"
    return "git error"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class GitHub:
    def __init__(self, token: str) -> None:
        self._token = token
        self._opener = build_opener(NoRedirect())

    def request(self, method: str, path: str, body: Any = None) -> Any:
        request = Request(
            API + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "User-Agent": "matchforge-pr-delivery",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        # Reads are idempotent and retry with bounded, jittered backoff. A
        # mutation is sent once: the caller reconciles GitHub state before any
        # new attempt, so an unconfirmed merge or update is never repeated blindly.
        attempts = GET_ATTEMPTS if method == "GET" else 1
        route, started = operation(method, path), time.monotonic()
        for attempt in range(1, attempts + 1):
            delay = min(2 ** (attempt - 1), 8)
            try:
                with self._opener.open(request, timeout=REQUEST_TIMEOUT) as response:
                    raw = response.read()
                return json.loads(raw) if raw else None
            except HTTPError as error:
                status, cause, detail = error.code, "", github_message(error)
                if status == 429:
                    retry_after = error.headers.get("Retry-After", "") if error.headers else ""
                    if retry_after.isdecimal():
                        delay = min(int(retry_after), 30)
                if status not in RETRYABLE:
                    attempts = attempt
            except TimeoutError:
                status, cause, detail = 0, "timeout", "connection or response error"
            except URLError as error:
                timed_out = isinstance(error.reason, TimeoutError)
                status, detail = 0, "connection or response error"
                cause = "timeout" if timed_out else "connection"
            except (ValueError, OSError):
                status, cause, detail = 0, "response", "connection or response error"
            if attempt >= attempts:
                raise GitHubError(
                    method,
                    status,
                    detail,
                    route=route,
                    attempts=attempt,
                    elapsed=time.monotonic() - started,
                    cause=cause,
                ) from None
            sleep(jitter(0, delay))
        raise AssertionError("unreachable")

    def get(self, path: str) -> Any:
        return self.request("GET", REPO + path)

    def write(self, method: str, path: str, body: Any) -> Any:
        return self.request(method, REPO + path, body)

    def pages(
        self, path: str, *, field: str | None = None, **query: str
    ) -> Iterator[dict[str, Any]]:
        for page in range(1, 101):
            result = self.get(f"{path}?{urlencode(dict(query, per_page=100, page=page))}")
            rows = result[field] if field else result
            yield from rows
            if len(rows) < 100:
                return
        raise GitHubError("GET", 0, "pagination bound exceeded")

    def git_fetch(self, directory: Path, *refs: str, timeout: int = FETCH_BUDGET) -> None:
        """Fetch within one bounded budget, retrying only transient transport failures."""
        # The token travels in the environment (readable only by this UID and
        # root), never in argv, and no credential helper or gh login is needed.
        basic = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
        environment = {
            **os.environ,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
        }
        command = [
            "git",
            "-C",
            str(directory),
            "-c",
            "credential.helper=",
            # A stalled transfer ("early EOF") aborts after 30 s below 1 KB/s
            # instead of consuming the whole budget.
            "-c",
            "http.lowSpeedLimit=1024",
            "-c",
            "http.lowSpeedTime=30",
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-write-fetch-head",
            "--no-recurse-submodules",
            f"https://github.com/{REPOSITORY}.git",
            *refs,
        ]
        started = time.monotonic()
        deadline = started + timeout
        for attempt in range(1, FETCH_ATTEMPTS + 1):
            remaining = deadline - time.monotonic()
            try:
                result = subprocess.run(
                    command,
                    env=environment,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                    timeout=max(remaining, 1),
                )
            except subprocess.TimeoutExpired:
                cause, code = "timeout", None
            else:
                if result.returncode == 0:
                    return
                cause, code = classify_fetch(result.stderr), result.returncode
            failure = FetchError(cause, code, attempt, time.monotonic() - started)
            pause = jitter(0, min(5 * attempt, 15))
            if (
                not failure.transient
                or attempt == FETCH_ATTEMPTS
                or time.monotonic() + pause + 20 >= deadline
            ):
                raise failure
            sleep(pause)


def github_message(error: HTTPError) -> str:
    """GitHub's JSON error message, which names the failed rule (for example 422)."""
    try:
        value = json.loads(error.read(4096) or b"{}")
    except (OSError, ValueError):
        return ""
    return safe_text(value.get("message", "")) if isinstance(value, dict) else ""


def b64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def private_file(path: Path) -> None:
    state = path.lstat()
    if not stat.S_ISREG(state.st_mode) or state.st_uid != os.getuid() or state.st_mode & 0o077:
        raise ValueError(f"{path.name} must be a regular owner-only file")


class App:
    def __init__(self, directory: Path, *, authority: bool = False) -> None:
        self.authority = authority
        self.key = directory / "app.pem"
        private_file(self.key)
        settings = directory / "app.json"
        private_file(settings)
        metadata = json.loads(settings.read_text())
        self.id = int(metadata["id"])
        self.slug = str(metadata["slug"])
        self.bot = f"{self.slug}[bot]"
        self._installation: int | None = None
        self._tokens: dict[tuple[tuple[str, str], ...], tuple[float, GitHub]] = {}

    def _jwt(self) -> str:
        now = int(time.time())
        claims = json.dumps({"iat": now - 60, "exp": now + 480, "iss": self.id}).encode()
        payload = b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + b64(claims)
        signature = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(self.key)],
            input=payload,
            capture_output=True,
            timeout=10,
            check=True,
        ).stdout
        return (payload + b"." + b64(signature)).decode()

    def client(self, permissions: dict[str, str]) -> GitHub:
        scope = tuple(sorted(permissions.items()))
        cached = self._tokens.get(scope)
        if cached and cached[0] > time.time() + 120:
            return cached[1]
        signer = GitHub(self._jwt())
        if self._installation is None:
            installed = signer.get("/installation")
            if installed["repository_selection"] != "selected" or installed["app_id"] != self.id:
                raise ValueError(
                    "Install the delivery App only on the selected MatchForge repository"
                )
            if self.authority and installed["permissions"] != AUTHORITY_PERMISSIONS:
                raise ValueError(
                    "Owner Authorization App must have only Checks write and read-only "
                    "Contents, Issues, Metadata and Pull requests"
                )
            installation = int(installed["id"])
            inventory = signer.request(
                "POST",
                f"/app/installations/{installation}/access_tokens",
                {"permissions": {"metadata": "read"}},
            )
            inventory_api = GitHub(inventory["token"])
            repositories = inventory_api.request("GET", "/installation/repositories?per_page=2")
            selected = [repo["full_name"] for repo in repositories["repositories"]]
            if repositories["total_count"] != 1 or selected != [REPOSITORY]:
                raise ValueError("The delivery App installation can access another repository")
            self._installation = installation
        token = signer.request(
            "POST",
            f"/app/installations/{self._installation}/access_tokens",
            {"repositories": [REPOSITORY.split("/")[1]], "permissions": permissions},
        )
        client = GitHub(token["token"])
        self._tokens[scope] = (clock(token["expires_at"]).timestamp(), client)
        return client
