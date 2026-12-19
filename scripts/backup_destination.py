"""Encrypted Restic destinations: an enrolled external drive or an S3 bucket.

``BackupConfig.load`` is always the enrolled drive, which the release agent also uses.
``BackupConfig.selected`` is the destination Admin backups use, chosen by
``MATCHFORGE_BACKUP_DESTINATION`` (DRIVE or S3).
"""

from __future__ import annotations

import argparse
import contextlib
import ipaddress
import json
import os
import plistlib
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from scripts.backup_recovery import recovery_estimate
from scripts.capture_architecture_v2_baseline import ROOT
from scripts.recovery_scope import load_plan

DRIVE, S3 = "DRIVE", "S3"
# Failures that usually pass by themselves. Every other failure needs a person.
TRANSIENT = frozenset({"DATABASE_UNAVAILABLE", "REPOSITORY_LOCKED", "STORAGE_UNREACHABLE"})


class BackupError(ValueError):
    def __init__(self, code: str, message: str, *, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ObjectStore:
    endpoint: str
    bucket: str
    prefix: str
    region: str
    credentials_file: str

    @property
    def url(self) -> str:
        return "s3:" + "/".join(filter(None, (self.endpoint, self.bucket, self.prefix)))

    @classmethod
    def load(cls) -> ObjectStore:
        values = {
            key: os.environ.get("MATCHFORGE_BACKUP_S3_" + key, "").strip()
            for key in ("ENDPOINT", "BUCKET", "PREFIX", "REGION", "CREDENTIALS_FILE")
        }
        if not all(values[key] for key in ("ENDPOINT", "BUCKET", "CREDENTIALS_FILE")):
            raise BackupError(
                "UNCONFIGURED", "Set the S3 endpoint, bucket and credentials file first."
            )
        endpoint, prefix = values["ENDPOINT"].rstrip("/"), values["PREFIX"].strip("/")
        if not secure_endpoint(endpoint):
            raise BackupError(
                "UNCONFIGURED",
                "The S3 endpoint must be an https URL without a path or credentials. "
                "Plain http is accepted only for a private address.",
            )
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", values["BUCKET"]) or (
            prefix and not re.fullmatch(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*", prefix)
        ):
            raise BackupError("UNCONFIGURED", "The S3 bucket name or prefix is not valid.")
        return cls(endpoint, values["BUCKET"], prefix, values["REGION"], values["CREDENTIALS_FILE"])


def secure_endpoint(endpoint: str) -> bool:
    try:
        parts = urlsplit(endpoint)
        host, _ = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return False
    if not host or parts.username or parts.path or parts.query or parts.fragment:
        return False
    if parts.scheme == "https":
        return True
    try:
        private = ipaddress.ip_address(host).is_private
    except ValueError:
        private = "." not in host or host.endswith(".local")
    return parts.scheme == "http" and private


@dataclass(frozen=True)
class BackupConfig:
    mount: Path
    volume_uuid: str
    repository_id: str
    password_file: str
    keychain_service: str
    store: ObjectStore | None = None

    @property
    def kind(self) -> str:
        return S3 if self.store else DRIVE

    def describe(self, volume: dict[str, Any] | None = None) -> dict[str, Any]:
        """What the Admin page may show. Never a key, password or credentials path."""
        shared = {"kind": self.kind, "repository_id": self.repository_id}
        if self.store is None:
            described: dict[str, Any] = {
                **shared,
                "volume_uuid": self.volume_uuid,
                "mount_path": str(self.mount),
                "repository_path": str(self.mount / "MatchForgeBackup"),
                "storage": "EXTERNAL",
            }
            if volume:
                for key in ("volume_name", "filesystem", "free_bytes", "capacity_bytes"):
                    if volume.get(key) is not None:
                        described[key] = volume[key]
            return described
        return {
            **shared,
            "endpoint": self.store.endpoint,
            "bucket": self.store.bucket,
            "prefix": self.store.prefix,
            "region": self.store.region,
        }

    @classmethod
    def selected(cls) -> BackupConfig:
        kind = os.environ.get("MATCHFORGE_BACKUP_DESTINATION") or DRIVE
        if kind == DRIVE:
            return cls.load()
        if kind != S3:
            raise BackupError("UNCONFIGURED", "Set the backup destination to DRIVE or S3.")
        return cls.object_store(os.environ.get("MATCHFORGE_BACKUP_S3_REPOSITORY_ID", ""))

    @classmethod
    def object_store(cls, repository_id: str) -> BackupConfig:
        if os.environ.get("MATCHFORGE_BACKUP_ENABLED") != "true":
            raise BackupError(
                "DISABLED", "Backup activation is disabled. Complete the S3 setup first."
            )
        store = ObjectStore.load()
        if not repository_id:
            raise BackupError(
                "UNCONFIGURED", "Initialise the S3 repository and record its repository ID."
            )
        if os.environ.get("MATCHFORGE_BACKUP_RECOVERY_KEY_RETAINED") != "true":
            raise BackupError("UNCONFIGURED", "Retain a separate copy of the recovery password.")
        return cls(
            Path(),
            "",
            repository_id,
            os.environ.get("MATCHFORGE_BACKUP_PASSWORD_FILE", ""),
            os.environ.get("MATCHFORGE_BACKUP_KEYCHAIN_SERVICE", ""),
            store,
        )

    @classmethod
    def load(cls) -> BackupConfig:
        if os.environ.get("MATCHFORGE_BACKUP_ENABLED") != "true":
            raise BackupError(
                "DISABLED",
                "Backup activation is disabled. Complete drive and recovery-key setup first.",
            )
        values = [
            os.environ.get("MATCHFORGE_BACKUP_" + key, "")
            for key in ("MOUNT", "VOLUME_UUID", "REPOSITORY_ID")
        ]
        if not all(values) or os.environ.get("MATCHFORGE_BACKUP_RECOVERY_KEY_RETAINED") != "true":
            raise BackupError(
                "UNCONFIGURED", "Enroll the external drive and retain a separate recovery password."
            )
        return cls(
            Path(values[0]),
            values[1],
            values[2],
            os.environ.get("MATCHFORGE_BACKUP_PASSWORD_FILE", ""),
            os.environ.get("MATCHFORGE_BACKUP_KEYCHAIN_SERVICE", ""),
        )


def validate_volume(info: dict[str, Any], config: BackupConfig, mounted: bool) -> None:
    if not mounted or info.get("MountPoint") != str(config.mount):
        raise BackupError(
            "DISCONNECTED", "Connect the enrolled external drive at its configured mount point."
        )
    if info.get("Internal") is not False or info.get("VolumeUUID") != config.volume_uuid:
        raise BackupError(
            "WRONG_DRIVE", "This is not the enrolled external drive. Reconnect the correct drive."
        )
    if info.get("WritableVolume", info.get("Writable")) is not True:
        raise BackupError(
            "READ_ONLY", "The external drive is read-only. Check its permissions and filesystem."
        )
    if not info.get("FilesystemType"):
        raise BackupError(
            "FILESYSTEM_UNKNOWN", "The external drive filesystem could not be verified."
        )


def _external_drive_info(ident: str, enrolled_uuid: str) -> dict[str, Any] | None:
    try:
        raw = subprocess.run(
            ["diskutil", "info", "-plist", ident],
            capture_output=True,
            check=True,
        ).stdout
        info = plistlib.loads(raw)
        mount = info.get("MountPoint")
        if not mount or info.get("Internal") is not False:
            return None
        usage = shutil.disk_usage(mount)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException):
        return None
    uuid = str(info.get("VolumeUUID") or "")
    return {
        "volume_name": info.get("VolumeName") or Path(mount).name,
        "mount_point": str(mount),
        "repository_path": str(Path(mount) / "MatchForgeBackup"),
        "volume_uuid": uuid,
        "filesystem": str(info.get("FilesystemType") or ""),
        "filesystem_encrypted": info.get("Encryption") is True,
        "writable": info.get("WritableVolume", info.get("Writable")) is True,
        "free_bytes": usage.free,
        "capacity_bytes": usage.total,
        "bus": str(info.get("BusProtocol") or ""),
        "storage": "EXTERNAL",
        "enrolled": bool(enrolled_uuid and uuid == enrolled_uuid),
    }


def discover_external_drives(enrolled_uuid: str = "") -> list[dict[str, Any]]:
    """List mounted external volumes via diskutil, or [] if unavailable."""
    try:
        listing = subprocess.run(
            ["diskutil", "list", "-plist", "external"],
            capture_output=True,
            check=True,
        )
        parsed = plistlib.loads(listing.stdout)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException):
        return []
    identifiers: list[str] = []
    for disk in parsed.get("AllDisksAndPartitions", []):
        for key in ("Partitions", "APFSVolumes"):
            for child in disk.get(key, []):
                if child.get("MountPoint") and child.get("DeviceIdentifier"):
                    identifiers.append(str(child["DeviceIdentifier"]))
        if disk.get("MountPoint") and disk.get("DeviceIdentifier"):
            identifiers.append(str(disk["DeviceIdentifier"]))
    drives: list[dict[str, Any]] = []
    seen_mounts: set[str] = set()
    for ident in identifiers:
        entry = _external_drive_info(ident, enrolled_uuid)
        if entry is not None and entry["mount_point"] not in seen_mounts:
            seen_mounts.add(entry["mount_point"])
            drives.append(entry)
    return drives


def inspect_volume(config: BackupConfig) -> dict[str, Any]:
    if not config.mount.is_absolute() or config.mount.is_symlink():
        raise BackupError("WRONG_DRIVE", "Configure the actual external volume mount point.")
    try:
        result = subprocess.run(
            ["diskutil", "info", "-plist", str(config.mount)],
            capture_output=True,
            check=True,
            timeout=15,
        )
        info = plistlib.loads(result.stdout)
        validate_volume(info, config, os.path.ismount(config.mount))
        usage = shutil.disk_usage(config.mount)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException) as error:
        raise BackupError(
            "DISCONNECTED", "Connect the enrolled external drive and retry."
        ) from error
    return {
        "volume_name": info.get("VolumeName") or config.mount.name,
        "mount_point": str(config.mount),
        "repository_path": str(config.mount / "MatchForgeBackup"),
        "volume_uuid": config.volume_uuid,
        "filesystem": info["FilesystemType"],
        "filesystem_encrypted": info.get("Encryption") is True,
        "writable": info.get("WritableVolume", info.get("Writable")) is True,
        "free_bytes": usage.free,
        "capacity_bytes": usage.total,
        "bus": str(info.get("BusProtocol") or ""),
        "storage": "EXTERNAL",
        "device_id": config.mount.stat().st_dev,
    }


def revalidate_destination(config: BackupConfig, expected_device_id: int | None) -> dict[str, Any]:
    """Re-verify that the enrolled external volume is still mounted at the same device."""
    if config.store is not None:
        return {}
    if not os.path.ismount(config.mount):
        raise BackupError(
            "DISCONNECTED",
            f"The external drive at {config.mount} is no longer mounted. Reconnect it and retry.",
        )
    try:
        current_dev = config.mount.stat().st_dev
    except OSError as error:
        raise BackupError(
            "DISCONNECTED",
            f"The external drive at {config.mount} is unavailable. Reconnect it and retry.",
        ) from error
    if expected_device_id is not None and current_dev != expected_device_id:
        raise BackupError(
            "WRONG_DRIVE",
            "The volume at the backup mount point changed during the backup. "
            "Reconnect the enrolled drive.",
        )
    return inspect_volume(config)


def owner_only_text(path: Path) -> str:
    """Read a secret file that only its owner can read."""
    metadata = path.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
        or not (content := path.read_text()).strip()
    ):
        raise OSError("unprotected secret file")
    return content


def object_store_environment(store: ObjectStore) -> dict[str, str]:
    """Hand Restic the bucket's keys, from the one file that holds them."""
    names = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")
    try:
        pairs = (
            line.partition("=")
            for line in owner_only_text(Path(store.credentials_file)).splitlines()
            if line.strip() and not line.startswith("#")
        )
        values = {name.strip(): value.strip() for name, _, value in pairs}
        if not values.keys() <= set(names) or not all(values.get(name) for name in names[:2]):
            raise ValueError("unexpected credentials")
    except (OSError, ValueError) as error:
        raise BackupError(
            "CREDENTIALS",
            "Use an owner-only S3 credentials file (chmod 600) with AWS_ACCESS_KEY_ID "
            "and AWS_SECRET_ACCESS_KEY.",
        ) from error
    return {**values, **({"AWS_DEFAULT_REGION": store.region} if store.region else {})}


def credential_environment(config: BackupConfig) -> dict[str, str]:
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith(("RESTIC_", "AWS_"))
    }
    environment["GOMAXPROCS"] = os.environ.get("MATCHFORGE_BACKUP_GOMAXPROCS") or str(
        min(max(os.cpu_count() or 4, 2), 8)
    )
    if config.password_file and not config.keychain_service:
        path = Path(config.password_file)
        try:
            owner_only_text(path)
        except OSError as error:
            raise BackupError(
                "CREDENTIALS",
                "Use an owner-only nonempty password file (chmod 600), or macOS Keychain.",
            ) from error
        environment["RESTIC_PASSWORD_FILE"] = str(path.resolve())
    elif config.keychain_service and not config.password_file:
        command = [
            "/usr/bin/security",
            "find-generic-password",
            "-a",
            pwd.getpwuid(os.getuid()).pw_name,
            "-s",
            config.keychain_service,
            "-w",
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                check=True,
                timeout=15,
            )
            if not result.stdout.strip():
                raise ValueError("empty Keychain password")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise BackupError(
                "CREDENTIALS", "Unlock the enrolled backup password in macOS Keychain."
            ) from error
        environment["RESTIC_PASSWORD_COMMAND"] = shlex.join(command)
    else:
        raise BackupError(
            "CREDENTIALS", "Configure exactly one password source: Keychain or an owner-only file."
        )
    if config.store is not None:
        environment.update(object_store_environment(config.store))
    return environment


def restic_failure(stderr: str, exit_code: int) -> BackupError:
    """Name the cause an administrator can act on. The private log keeps the output."""
    text = stderr.lower()
    for code, needles, message in (
        (
            "CREDENTIALS",
            ("wrong password",),
            "The repository password is wrong. Check the Keychain item or password file.",
        ),
        (
            "STORAGE_ACCESS_DENIED",
            (
                "access denied",
                "accessdenied",
                "invalidaccesskeyid",
                "signaturedoesnotmatch",
                "access key id you provided does not exist",
                "signature we calculated",
                "forbidden",
            ),
            "The storage provider refused the credentials. Check the key and its bucket access.",
        ),
        (
            "BUCKET_MISSING",
            ("nosuchbucket", "bucket does not exist"),
            "The bucket does not exist. Check its name and region.",
        ),
        (
            "LOW_SPACE",
            ("no space left", "quotaexceeded", "xminiostoragefull"),
            "The destination is full. Free space or raise its quota; no backup was deleted.",
        ),
        (
            "DISCONNECTED",
            (
                "input/output error",
                "device not configured",
                "no such device",
                "device is not configured",
                "resource busy",
            ),
            "The external backup drive was disconnected or became unreadable during the operation. "
            "Reconnect it and retry; previous backups are preserved.",
        ),
        (
            "READ_ONLY",
            ("read-only file system",),
            "The external drive became read-only. Check its permissions and filesystem.",
        ),
        (
            "PERMISSION_DENIED",
            ("permission denied", "operation not permitted"),
            "The backup destination refused write permission. Check drive permissions and retry.",
        ),
        (
            "REPOSITORY_LOCKED",
            ("already locked", "unable to create lock"),
            "Another operation is using the repository. The backup can be retried.",
        ),
        (
            "STORAGE_UNREACHABLE",
            (
                "no such host",
                "connection refused",
                "connection reset",
                "i/o timeout",
                "network is unreachable",
                "tls handshake",
                "bad gateway",
                "service unavailable",
                "deadline exceeded",
                "unexpected eof",
            ),
            "The storage endpoint could not be reached. Check the network and the endpoint.",
        ),
    ):
        if any(needle in text for needle in needles):
            return BackupError(code, message)
    if exit_code == 10:
        return BackupError("REPOSITORY_MISSING", "No backup repository exists at the destination.")
    return BackupError(
        "VERIFICATION_FAILED",
        "Backup repository operation failed. Check the drive, password, "
        "capacity and repository integrity.",
    )


class Restic:
    def __init__(
        self, repository: Path, environment: dict[str, str], device_id: int | None = None
    ) -> None:
        self.repository = repository
        self.environment = environment
        self.binary = str(ROOT / ".tools/bin/restic")
        self.device_id = device_id

    @contextlib.contextmanager
    def invocation(self, arguments: tuple[str, ...]) -> Iterator[tuple[list[str], dict[str, Any]]]:
        """Pin the repository directory, so a replaced mount cannot receive writes."""
        descriptor = os.open(self.repository, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if self.device_id is not None and os.fstat(descriptor).st_dev != self.device_id:
                raise BackupError(
                    "WRONG_DRIVE",
                    "The repository moved to another filesystem; reconnect the enrolled drive.",
                )
            yield (
                [
                    sys.executable,
                    "-c",
                    "import os,sys; os.fchdir(int(sys.argv[1])); "
                    "os.execve(sys.argv[2],sys.argv[2:],os.environ)",
                    str(descriptor),
                    self.binary,
                    "--repo",
                    ".",
                    "--no-cache",
                    *arguments,
                ],
                {"env": self.environment, "pass_fds": (descriptor,)},
            )
        finally:
            os.close(descriptor)

    def run(self, *arguments: str, timeout: int | None = 14400) -> str:
        try:
            with self.invocation(arguments) as (command, options):
                result: subprocess.CompletedProcess[str] = subprocess.run(
                    command, capture_output=True, text=True, timeout=timeout, **options
                )
        except (OSError, subprocess.SubprocessError) as error:
            raise self.unavailable(error) from error
        if result.returncode:
            raise self.failed(arguments, result.returncode, result.stderr)
        return result.stdout

    def stream(
        self,
        *arguments: str,
        on_status: Callable[[dict[str, Any]], None],
        environment: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Run a ``--json`` command, report its progress and return its summary.

        An interrupted command gets time to finish its uploads and remove its lock.
        """
        summary: dict[str, Any] = {}
        with tempfile.TemporaryFile("w+") as errors:
            try:
                with self.invocation(arguments) as (command, options):
                    options["env"] = {**options["env"], **(environment or {})}
                    process = subprocess.Popen(
                        command, stdout=subprocess.PIPE, stderr=errors, text=True, **options
                    )
            except OSError as error:
                raise self.unavailable(error) from error
            try:
                assert process.stdout is not None
                for line in process.stdout:
                    event = json.loads(line) if line.startswith("{") else {}
                    if event.get("message_type") == "status":
                        on_status(event)
                    elif event.get("message_type") == "summary":
                        summary = event
                process.wait()
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=45)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                if process.stdout is not None:
                    process.stdout.close()
            if process.returncode:
                errors.seek(0)
                raise self.failed(arguments, process.returncode, errors.read())
        return summary

    @staticmethod
    def unavailable(error: Exception) -> BackupError:
        del error
        return BackupError(
            "INTERRUPTED",
            "Backup command interrupted or unavailable. Check Restic 0.19.1 and retry manually.",
        )

    @staticmethod
    def failed(arguments: tuple[str, ...], exit_code: int, stderr: str) -> BackupError:
        # Restic never prints the password; the protected run log keeps the cause.
        print(
            json.dumps(
                {
                    "status": "RECOVERY_DIAGNOSTIC",
                    "private_restic_command": arguments[0] if arguments else None,
                    "private_restic_exit_code": exit_code,
                    # The cause is near the start; a Go stack trace fills the end.
                    "private_restic_stderr": stderr
                    if len(stderr) <= 4000
                    else f"{stderr[:2000]}\n…\n{stderr[-2000:]}",
                }
            ),
            file=sys.stderr,
        )
        return restic_failure(stderr, exit_code)

    def require_version(self) -> None:
        version = subprocess.run(
            [self.binary, "version"], capture_output=True, text=True, check=True
        )
        if not version.stdout.startswith("restic 0.19.1 "):
            raise BackupError("TOOL_VERSION", "Use tested Restic version 0.19.1.")

    identity_timeout: int | None = None

    def stored_bytes(self) -> int:
        return sum(
            path.stat().st_size
            for path in self.repository.rglob("*")
            if path.is_file() and not path.is_symlink()
        )

    def identity(self) -> str:
        """The repository ID, read without a lock because it never changes.

        A killed command leaves its lock behind. Every attempt reads the ID before it can
        clear that lock, so taking one here would make the failure permanent.
        """
        self.require_version()
        value = json.loads(self.run("--no-lock", "cat", "config", timeout=self.identity_timeout))
        if value["version"] != 2:
            raise BackupError(
                "REPOSITORY_VERSION", "An encrypted Restic version 2 repository is required."
            )
        return str(value["id"])


class ObjectStoreRestic(Restic):
    """A repository in a bucket. Restic's own S3 backend retries and resumes uploads."""

    identity_timeout = 60

    def __init__(self, store: ObjectStore, environment: dict[str, str]) -> None:
        super().__init__(Path(), environment)
        self.store = store

    @contextlib.contextmanager
    def invocation(self, arguments: tuple[str, ...]) -> Iterator[tuple[list[str], dict[str, Any]]]:
        command = [self.binary, "--repo", self.store.url, "--no-cache", *arguments]
        yield command, {"env": self.environment}

    @staticmethod
    def unavailable(error: Exception) -> BackupError:
        if isinstance(error, subprocess.TimeoutExpired):
            # Restic keeps retrying most failures; its messages so far name the cause.
            output = error.stderr or b""
            cause = restic_failure(
                output.decode(errors="replace") if isinstance(output, bytes) else output, 1
            )
            if cause.code != "VERIFICATION_FAILED":
                return cause
            return BackupError(
                "STORAGE_UNREACHABLE", "The storage endpoint did not answer in time."
            )
        return Restic.unavailable(error)

    def stored_bytes(self) -> int:
        stats = json.loads(self.run("stats", "--json", "--mode", "raw-data"))
        return int(stats["total_size"])


def inspect_destination(config: BackupConfig) -> dict[str, Any]:
    """The drive's current state, or {} for object storage, which has no volume."""
    return inspect_volume(config) if config.store is None else {}


def destination(config: BackupConfig) -> tuple[Restic, dict[str, Any]]:
    if config.store is not None:
        remote = ObjectStoreRestic(config.store, credential_environment(config))
        if remote.identity() != config.repository_id:
            raise BackupError(
                "WRONG_REPOSITORY", "The encrypted repository identity differs from enrollment."
            )
        return remote, {}
    volume = inspect_volume(config)
    repository = config.mount / "MatchForgeBackup"
    if repository.is_symlink() or not (repository / "config").is_file():
        raise BackupError(
            "REPOSITORY_MISSING",
            "Initialize the dedicated MatchForgeBackup repository explicitly; "
            "existing drive files are preserved.",
        )
    restic = Restic(repository, credential_environment(config), volume["device_id"])
    if restic.identity() != config.repository_id:
        raise BackupError(
            "WRONG_REPOSITORY", "The encrypted repository identity differs from enrollment."
        )
    return restic, volume


def require_capacity(available: int, required: int, capacity: int) -> bool:
    if available < required:
        shortfall = required - available
        raise BackupError(
            "LOW_SPACE",
            f"Insufficient capacity: at least {shortfall:,} more bytes needed. "
            "No files were omitted or deleted.",
        )
    return available - required < capacity // 5


def enroll_object_store(password_file: str, keychain_service: str) -> None:
    """Create the repository in an existing bucket. Restic refuses one that already exists."""
    config = replace(
        BackupConfig(Path(), "", "", password_file, keychain_service), store=ObjectStore.load()
    )
    assert config.store is not None
    restic = ObjectStoreRestic(config.store, credential_environment(config))
    restic.require_version()
    restic.run("init", "--repository-version", "2", timeout=120)
    print(json.dumps({"repository_id": restic.identity(), "operating_activation": False}))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Explicitly enroll a new encrypted repository on a drive or in an S3 bucket."
    )
    parser.add_argument("--s3", action="store_true", help="initialise the configured S3 bucket")
    parser.add_argument("--mount", type=Path)
    parser.add_argument("--volume-uuid")
    secrets = parser.add_mutually_exclusive_group(required=True)
    secrets.add_argument("--password-file", default="")
    secrets.add_argument("--keychain-service", default="")
    parser.add_argument("--recovery-key-retained", action="store_true", required=True)
    parser.add_argument("--recoverable-inventory", type=Path)
    args = parser.parse_args()
    if args.s3:
        enroll_object_store(args.password_file, args.keychain_service)
        return
    if args.mount is None or args.volume_uuid is None:
        parser.error("--mount and --volume-uuid are required for a drive")
    config = BackupConfig(
        args.mount, args.volume_uuid, "", args.password_file, args.keychain_service
    )
    volume = inspect_volume(config)
    repository = config.mount / "MatchForgeBackup"
    if repository.exists() or repository.is_symlink():
        raise BackupError(
            "REPOSITORY_EXISTS",
            "Destination already exists; authenticate it without reinitializing.",
        )
    restic = Restic(repository, credential_environment(config), volume["device_id"])
    restic.require_version()
    estimate = recovery_estimate(
        Path(os.environ.get("FOOTBALL_DATA_ROOT", str(ROOT / ".local/football-data"))),
        load_plan(args.recoverable_inventory) if args.recoverable_inventory else None,
    )
    headroom_warning = require_capacity(
        volume["free_bytes"], estimate["estimated_staging_bytes"], volume["capacity_bytes"]
    )
    descriptor = os.open(config.mount, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(descriptor).st_dev != volume["device_id"]:
            raise BackupError("WRONG_DRIVE", "Volume changed during enrollment.")
        os.mkdir("MatchForgeBackup", mode=0o700, dir_fd=descriptor)
    finally:
        os.close(descriptor)
    inspect_volume(config)
    restic.run("init", "--repository-version", "2")
    print(
        json.dumps(
            {
                "repository_id": restic.identity(),
                "operating_activation": False,
                "estimated_staging_bytes": estimate["estimated_staging_bytes"],
                "headroom_warning": headroom_warning,
            }
        )
    )


if __name__ == "__main__":
    main()
