"""GitHub API access with repository-scoped, short-lived App credentials."""

from __future__ import annotations

import base64
import json
import os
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


class GitHubError(RuntimeError):
    def __init__(self, method: str, status: int, detail: str = "") -> None:
        super().__init__(f"GitHub {method} returned {status}" + (f": {detail}" if detail else ""))
        self.status = status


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
        attempts = 3 if method == "GET" else 1
        for attempt in range(attempts):
            try:
                with self._opener.open(request, timeout=15) as response:
                    raw = response.read()
                return json.loads(raw) if raw else None
            except HTTPError as error:
                failure = GitHubError(method, error.code)
                if error.code not in {429, 500, 502, 503, 504}:
                    raise failure from None
            except (URLError, TimeoutError, ValueError):
                failure = GitHubError(method, 0, "connection or response error")
            if attempt + 1 < attempts:
                time.sleep(2**attempt)
        raise failure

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

    def git_fetch(self, directory: Path, *refs: str, timeout: int = 120) -> None:
        # The token travels in the environment (readable only by this UID and
        # root), never in argv, and no credential helper or gh login is needed.
        basic = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
        subprocess.run(
            [
                "git",
                "-C",
                str(directory),
                "-c",
                "credential.helper=",
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                f"https://github.com/{REPOSITORY}.git",
                *refs,
            ],
            env={
                **os.environ,
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
                "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_NO_REPLACE_OBJECTS": "1",
            },
            check=True,
            timeout=timeout,
        )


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
