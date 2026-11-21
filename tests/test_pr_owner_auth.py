"""Issue #413: one owner policy for passkey and SSH decisions."""

import hashlib
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts import pr_authority, pr_owner_cli
from scripts.pr_assessment import Blocked
from scripts.pr_controller import INDEPENDENT_GATE, Controller, OwnerAuthorizationMode
from scripts.pr_owner_auth import MARKER, OwnerAuthority, ssh_comment, ssh_message
from scripts.pr_passkey import ReviewScope
from scripts.pr_policy import OwnerDecisions, decision
from scripts.pr_review import Review
from scripts.pr_service import owner_authorization

LEGACY = "<!-- matchforge-owner-decision:v1 -->"
SCOPE = ReviewScope(7, "a" * 40, "b" * 40, "c" * 64, "d" * 64)


def keypair(path: Path, passphrase: str = "") -> Path:
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-f", str(path)], check=True
    )
    return path


def sign(key: Path, message: str) -> str:
    source = key.with_name(f"message-{hashlib.sha256(message.encode()).hexdigest()[:12]}")
    source.write_text(message)
    subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-n", "matchforge-delivery", "-f", str(key), str(source)],
        check=True,
        capture_output=True,
    )
    return source.with_name(source.name + ".sig").read_text().strip()


@pytest.fixture
def owner(tmp_path: Path) -> tuple[Path, OwnerDecisions]:
    key = keypair(tmp_path / "owner")
    return key, OwnerDecisions(key.with_suffix(".pub"))


class FakePasskeys:
    def __init__(self, result: str | None) -> None:
        self.result = result

    def decision(self, scope: ReviewScope) -> str | None:
        return self.result if scope == SCOPE else None


def comment(body: str) -> dict[str, Any]:
    return {"body": body, "user": {"login": "anyone"}}


def test_ssh_decision_binds_every_scope_field(owner: tuple[Path, OwnerDecisions]) -> None:
    key, decisions = owner
    signature = sign(key, ssh_message(SCOPE, "approve"))
    authority = OwnerAuthority(decisions)
    resolved = authority.resolve(SCOPE, [comment(ssh_comment("approve", signature))])
    assert resolved is not None and (resolved.kind, resolved.source) == ("approve", "SSH")
    for changed in (
        replace(SCOPE, head="e" * 40),
        replace(SCOPE, base="e" * 40),
        replace(SCOPE, number=8),
        replace(SCOPE, assessment_digest="e" * 64),
        replace(SCOPE, scope_digest="e" * 64),
    ):
        assert authority.resolve(changed, [comment(ssh_comment("approve", signature))]) is None
    # A signed approval relabelled as a rejection (or the reverse) does not verify.
    relabelled = comment(f"{MARKER}\nreject\n{signature}")
    assert authority.resolve(SCOPE, [relabelled]) is None


def test_untrusted_comments_and_legacy_format_cannot_authorize(
    tmp_path: Path, owner: tuple[Path, OwnerDecisions]
) -> None:
    key, decisions = owner
    stranger = keypair(tmp_path / "agent")
    authority = OwnerAuthority(decisions)
    forged = sign(stranger, ssh_message(SCOPE, "approve"))
    legacy = sign(key, decision("approve", "7", f"{SCOPE.head}\n{SCOPE.base}"))
    genuine = sign(key, ssh_message(SCOPE, "approve"))
    tampered = genuine.replace(genuine[60], "A" if genuine[60] != "A" else "B", 1)
    notes = [
        comment(ssh_comment("approve", forged)),
        comment(f"{LEGACY}\n{legacy}"),
        comment(ssh_comment("approve", tampered)),
        comment("I approve this. -- owner"),
        comment(f"{MARKER}\napprove\nnot a signature"),
    ]
    assert authority.resolve(SCOPE, notes) is None


def test_any_valid_rejection_wins(owner: tuple[Path, OwnerDecisions]) -> None:
    key, decisions = owner
    approve = comment(ssh_comment("approve", sign(key, ssh_message(SCOPE, "approve"))))
    reject = comment(ssh_comment("reject", sign(key, ssh_message(SCOPE, "reject"))))
    assert OwnerAuthority(decisions).resolve(SCOPE, [reject, approve]).kind == "reject"  # type: ignore[union-attr]
    passkey = OwnerAuthority(decisions, FakePasskeys("approve"))  # type: ignore[arg-type]
    assert passkey.resolve(SCOPE, [reject]).kind == "reject"  # type: ignore[union-attr]
    resolved = passkey.resolve(SCOPE, [])
    assert resolved is not None and resolved.source == "WebAuthn"
    rejected = OwnerAuthority(decisions, FakePasskeys("reject"))  # type: ignore[arg-type]
    assert rejected.resolve(SCOPE, [approve]).kind == "reject"  # type: ignore[union-attr]


class FakeRead:
    def __init__(self, runs: list[dict[str, Any]]) -> None:
        self.runs = runs

    def get(self, path: str) -> dict[str, Any]:
        assert "/check-runs?" in path
        return {"check_runs": self.runs}


class Registry:
    def __init__(self, notes: list[dict[str, Any]]) -> None:
        self.notes = notes

    def comments(self, _number: int) -> list[dict[str, Any]]:
        return self.notes


def run(app: int, conclusion: str, summary: str, run_id: int = 1) -> dict[str, Any]:
    return {
        "id": run_id,
        "app": {"id": app},
        "conclusion": conclusion,
        "output": {"summary": summary},
    }


def controller(
    runs: list[dict[str, Any]],
    notes: list[dict[str, Any]],
    decisions: OwnerDecisions,
    mode: OwnerAuthorizationMode | None,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Controller, Review]:
    monkeypatch.setattr(Review, "details", lambda self, tree: {})
    monkeypatch.setattr(Review, "scope", lambda self, base, details: SCOPE)

    class DeliveryChecks:
        app_id = 100

    review = Review({"number": 7, "head": {"sha": SCOPE.head}}, {}, 1, SCOPE.base, "HIGH")
    built = Controller(
        FakeRead(runs),  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        DeliveryChecks(),  # type: ignore[arg-type]
        Registry(notes),  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        decisions,
        lambda: True,
        mode,
    )
    return built, review


def test_controller_requires_exact_pinned_authority_check(
    owner: tuple[Path, OwnerDecisions], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, decisions = owner
    active = OwnerAuthorizationMode(200, True)
    approved = f"OWNER_APPROVED: WebAuthn approval of {SCOPE.fingerprint}"
    ok, review = controller([run(200, "success", approved)], [], decisions, active, monkeypatch)
    assert ok.authorization(review, SCOPE.base).endswith(SCOPE.fingerprint)
    # The delivery App (or any other App) cannot forge the independent check.
    for runs in (
        [run(100, "success", approved)],
        [run(200, "success", "OWNER_APPROVED: WebAuthn approval of " + "0" * 64)],
        [run(200, "failure", approved)],
        [],
    ):
        blocked, review = controller(runs, [], decisions, active, monkeypatch)
        with pytest.raises(Blocked, match="OWNER_APPROVAL_REQUIRED"):
            blocked.authorization(review, SCOPE.base)
    rejected = f"OWNER_REJECTED: WebAuthn rejection of {SCOPE.fingerprint}"
    blocked, review = controller(
        [run(200, "failure", rejected)], [], decisions, active, monkeypatch
    )
    with pytest.raises(Blocked, match="OWNER_REJECTED"):
        blocked.authorization(review, SCOPE.base)
    # Shadow mode does not consume the authority check yet.
    shadow, review = controller(
        [run(200, "success", approved)],
        [],
        decisions,
        OwnerAuthorizationMode(200, False),
        monkeypatch,
    )
    with pytest.raises(Blocked, match="OWNER_APPROVAL_REQUIRED"):
        shadow.authorization(review, SCOPE.base)


def test_controller_verifies_ssh_itself_and_rejection_blocks(
    owner: tuple[Path, OwnerDecisions], monkeypatch: pytest.MonkeyPatch
) -> None:
    key, decisions = owner
    approve = comment(ssh_comment("approve", sign(key, ssh_message(SCOPE, "approve"))))
    ok, review = controller([], [approve], decisions, None, monkeypatch)
    assert ok.authorization(review, SCOPE.base) == f"SSH approval of {SCOPE.fingerprint}"
    reject = comment(ssh_comment("reject", sign(key, ssh_message(SCOPE, "reject"))))
    approved = f"OWNER_APPROVED: WebAuthn approval of {SCOPE.fingerprint}"
    blocked, review = controller(
        [run(200, "success", approved)],
        [reject],
        decisions,
        OwnerAuthorizationMode(200, True),
        monkeypatch,
    )
    with pytest.raises(Blocked, match="OWNER_REJECTED"):
        blocked.authorization(review, SCOPE.base)


def test_delivery_and_authority_apps_must_differ() -> None:
    class DeliveryChecks:
        app_id = 100

    with pytest.raises(ValueError, match="distinct GitHub Apps"):
        Controller(
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            DeliveryChecks(),  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            lambda: True,
            OwnerAuthorizationMode(100, True),
        )


def test_authority_publishes_routine_and_exact_owner_decisions(
    owner: tuple[Path, OwnerDecisions], monkeypatch: pytest.MonkeyPatch
) -> None:
    key, decisions = owner
    service = object.__new__(pr_authority.Authority)
    service.tree = None  # type: ignore[assignment]
    service.authority = OwnerAuthority(decisions)
    review = Review({"number": 7, "head": {"sha": SCOPE.head}}, {}, 1, SCOPE.base, "HIGH")
    monkeypatch.setattr(Review, "details", lambda self, tree: {})
    monkeypatch.setattr(Review, "scope", lambda self, base, details: SCOPE)
    notes: list[dict[str, Any]] = []

    class Read:
        def pages(self, _path: str) -> list[dict[str, Any]]:
            return notes

    monkeypatch.setattr(pr_authority, "read_review", lambda *args: review)
    pull = {"number": 7}
    summary, success = service.evaluate(Read(), pull, SCOPE.base)  # type: ignore[arg-type]
    assert not success and summary.startswith("OWNER_APPROVAL_REQUIRED")
    notes.append(comment(ssh_comment("approve", sign(key, ssh_message(SCOPE, "approve")))))
    summary, success = service.evaluate(Read(), pull, SCOPE.base)  # type: ignore[arg-type]
    assert success and summary == f"OWNER_APPROVED: SSH approval of {SCOPE.fingerprint}"
    summary, success = service.evaluate(Read(), pull, "f" * 40)  # type: ignore[arg-type]
    assert not success and summary.startswith("BRANCH_BEHIND")
    routine = replace(review, risk="ROUTINE")
    monkeypatch.setattr(pr_authority, "read_review", lambda *args: routine)
    assert service.evaluate(Read(), pull, SCOPE.base) == (pr_authority.ROUTINE, True)  # type: ignore[arg-type]

    def blocked(*args: Any) -> Review:
        raise Blocked("RISK_MISMATCH: publish a HIGH assessment")

    monkeypatch.setattr(pr_authority, "read_review", blocked)
    assert service.evaluate(Read(), pull, SCOPE.base) == (  # type: ignore[arg-type]
        "RISK_MISMATCH: publish a HIGH assessment",
        False,
    )


def test_authority_refuses_agent_uid_and_shared_state(tmp_path: Path) -> None:
    state = tmp_path.resolve() / "state"
    state.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="dedicated non-root UID"):
        pr_authority.check_isolation(state, [os.getuid()])
    with pytest.raises(ValueError, match="dedicated non-root UID"):
        pr_authority.check_isolation(state, [])
    state.chmod(0o750)
    with pytest.raises(ValueError):
        pr_authority.check_isolation(state, [os.getuid() + 1])


def test_delivery_pin_is_strict(tmp_path: Path) -> None:
    assert owner_authorization(tmp_path) is None
    pin = tmp_path / "owner-authorization.json"
    pin.write_text(json.dumps({"app_id": 9, "mode": "active"}))
    pin.chmod(0o600)
    assert owner_authorization(tmp_path) == OwnerAuthorizationMode(9, True)
    pin.write_text(json.dumps({"app_id": "9", "mode": "on"}))
    with pytest.raises(ValueError):
        owner_authorization(tmp_path)
    pin.chmod(0o644)
    with pytest.raises(ValueError):
        owner_authorization(tmp_path)


def test_ssh_fallback_refuses_agents_and_unattended_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(pr_owner_cli.OwnerError, match="coding-agent"):
        pr_owner_cli.require_owner_terminal()
    monkeypatch.delenv("CLAUDECODE")
    for name in pr_owner_cli.AGENT_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(pr_owner_cli.OwnerError, match="interactive terminal"):
        pr_owner_cli.require_owner_terminal()
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    bare = keypair(tmp_path / "bare")
    problems = pr_owner_cli.key_custody(bare, bare.with_suffix(".pub"))
    assert any("no passphrase" in problem for problem in problems)
    protected = keypair(tmp_path / "protected", "correct horse battery")
    assert pr_owner_cli.key_custody(protected, protected.with_suffix(".pub")) == []
    mismatch = pr_owner_cli.key_custody(protected, bare.with_suffix(".pub"))
    assert any("pinned" in problem for problem in mismatch)
    assert pr_owner_cli.key_custody(tmp_path / "missing", bare)[0].startswith("Owner signing key")


def test_ssh_comment_rejects_non_signatures() -> None:
    with pytest.raises(ValueError):
        ssh_comment("approve", "hello")
    with pytest.raises(ValueError):
        ssh_message(SCOPE, "merge")  # type: ignore[arg-type]


def test_authority_check_name_is_stable() -> None:
    assert INDEPENDENT_GATE == "MatchForge Owner Authorization"


def test_authority_skips_unchanged_prs_until_a_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    service = object.__new__(pr_authority.Authority)
    service.seen = {}
    published: list[str] = []
    pulls = [{"number": 7, "head": {"sha": SCOPE.head}, "updated_at": "t1"}]

    class Read:
        def get(self, _path: str) -> dict[str, Any]:
            return {"object": {"sha": SCOPE.base}}

        def pages(self, _path: str, **_query: str) -> list[dict[str, Any]]:
            return pulls

        def git_fetch(self, *_args: str) -> None:
            return None

    class Publisher:
        def publish(self, head: str, summary: str, *, success: bool) -> None:
            published.append(summary)

    class Tree:
        path = Path("/nonexistent")

    service.tree = Tree()  # type: ignore[assignment]
    monkeypatch.setattr(service, "read", Read, raising=False)
    monkeypatch.setattr(service, "checks", Publisher, raising=False)
    monkeypatch.setattr(service, "evaluate", lambda *args: ("OWNER_APPROVAL_REQUIRED", False))
    service.cycle()
    service.cycle()
    assert len(published) == 1
    pulls[0]["updated_at"] = "t2"  # a new comment or push
    service.cycle()
    service.forget()  # a passkey decision
    service.cycle()
    assert len(published) == 3
