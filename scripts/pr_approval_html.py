"""Render the trusted transaction details before any authenticator prompt."""

from __future__ import annotations

from html import escape
from typing import Any

PAGE = "/admin/approvals"


def text(value: Any) -> str:
    return escape(str(value), quote=True)


def shell(body: str, *, script: str = "ceremony.js", title: str = "Owner approvals") -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{title} · MatchForge</title>
<link rel="stylesheet" href="{PAGE}/ceremony.css">
<script defer src="{PAGE}/{script}"></script>
</head><body><main>
<p><a href="{PAGE}">MatchForge Admin</a></p>
<h1>{title}</h1>{body}
</main></body></html>"""


def enrollment_page() -> str:
    """Local Touch ID enrollment opened by `make owner-auth-enroll` (Issue #430)."""
    return shell(
        """
<p id="feedback" role="status" aria-live="polite">Loading the enrollment session…</p>
<section id="create" hidden>
<p>This page was opened by <code>make owner-auth-enroll</code> in your terminal.
Create the owner passkey with Touch ID. Nothing is trusted until you sign it in the terminal.</p>
<button type="button" id="create-passkey">Create passkey with Touch ID</button>
</section>
<section id="compare" hidden>
<p>This page created the passkey with check code
<strong><code id="check-code"></code></strong>.
Return to the terminal. Sign with your owner SSH key only if it shows the same code.</p>
</section>
<section id="verify" hidden>
<p>The passkey is enrolled. Confirm it works with Touch ID; no pull request is approved.</p>
<button type="button" id="verify-passkey">Verify with Touch ID</button>
</section>
<section id="done" hidden>
<p>Enrollment verified. You can close this page; the terminal reports the result.</p>
</section>""",
        script="enroll.js",
        title="Owner passkey enrollment",
    )


def credentials(active: list[str]) -> str:
    options = "".join(
        f'<option value="{text(item)}">Passkey …{text(item[-12:])}</option>' for item in active
    )
    removal = (
        f"""
<label for="passkey-id">Registered passkey</label>
<select id="passkey-id">{options}</select>
<button type="button" id="revoke">Prepare removal</button>"""
        if options
        else ""
    )
    return f"""
<details{" open" if not active else ""}><summary>Manage passkeys ({len(active)} enrolled)</summary>
<p>Enroll a passkey from your own terminal with <code>make owner-auth-enroll</code>.
Removing one needs an owner-controlled SSH signature.</p>{removal}
<section id="owner-authorization" hidden>
<p>Save these exact lines from this trusted page to a file and sign it with
<code>ssh-keygen -Y sign -n matchforge-delivery -f "$owner_key" "$decision_file"</code>.
Paste the armored signature below. Keep your private signing capability outside MatchForge.</p>
<textarea id="credential-message" rows="7" readonly
aria-label="Exact owner authorization message"></textarea>
<label for="owner-signature">Armored SSH signature</label>
<textarea id="owner-signature" rows="4" autocomplete="off"></textarea>
<button type="button" id="authorize">Verify owner signature</button>
</section>
</details>"""


def detail(row: dict[str, Any], active: bool) -> str:
    title, number, head = (text(row[name]) for name in ("title", "number", "head"))
    if "binding" not in row:
        return completed(row)
    files = "".join(f"<li><code>{text(item)}</code></li>" for item in row["files"])
    followups = "".join(
        f"<li>{text(item['severity'])} · {text(item['timing'])} · {text(item['title'])}</li>"
        for item in row["follow_ups"]
    )
    problems = "".join(f"<li>{text(item)}</li>" for item in row["blocking_issues"])
    controls = ""
    if row["binding"] and row["state"] not in {"approved", "denied"}:
        if active:
            controls = f"""
<section aria-label="Owner decision" id="decision" data-pr="{number}"
data-binding="{text(row["binding"])}">
<button type="button" id="approve" disabled>Approve with passkey</button>
<button type="button" id="reject" disabled>Reject with passkey</button>
<a href="{PAGE}">Defer</a>
<button type="button" id="retry" hidden>Refresh decision challenge</button>
</section>"""
        else:
            controls = "<p>Enroll a passkey to decide this review.</p>"
    return f"""
<article>
<h2>PR #{number} · {title}</h2>
<dl>
<dt>Repository</dt><dd>{text(row["repository"])}</dd>
<dt>Author</dt><dd>{text(row["author"])}</dd>
<dt>Risk</dt><dd>{text(row["risk"])}</dd>
<dt>Status</dt><dd>{text(row["state"])}</dd>
<dt>Head</dt><dd><code>{head}</code></dd>
<dt>Live main</dt><dd><code>{text(row["base"])}</code></dd>
<dt>Decision fingerprint</dt><dd><code>{text(row["binding"] or "Unavailable")}</code></dd>
<dt>CI and Follow-Up Gate</dt><dd>{text(row["gate"])}</dd>
</dl>
<p><a href="{text(row["diff"])}" target="_blank" rel="noopener noreferrer">Review GitHub diff</a>
 · <a href="{text(row["assessment"])}" target="_blank"
rel="noopener noreferrer">Source assessment</a></p>
<h3>Assessed change summary</h3><p>{text(row["summary"])}</p>
<h3>Changed files</h3><ul>{files}</ul>
<h3>Assessed follow-ups</h3>{f"<ul>{followups}</ul>" if followups else "<p>None recorded.</p>"}
<h3>Assessment blockers</h3>{f"<ul>{problems}</ul>" if problems else "<p>None recorded.</p>"}
{controls}</article>"""


def completed(row: dict[str, Any]) -> str:
    number, title, state = (text(row[name]) for name in ("number", "title", "state"))
    sha = row.get("merge")
    merge = (
        f'<p><a href="https://github.com/sir-radar/match-forge/commit/{text(sha)}">'
        f"Merge <code>{text(sha)}</code></a></p>"
        if sha
        else ""
    )
    explanation = f"<p>{text(row['gate'])}</p>" if row.get("gate") else ""
    return f"<h2>PR #{number} · {title}</h2><p>{state}</p>{explanation}{merge}"


def handoff_page(target: str) -> str:
    """Finish an Admin handoff with a same-origin navigation (no script needed)."""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="0;url={text(target)}">
<title>Owner approvals · MatchForge</title>
</head><body><main><p>Owner session accepted.
<a href="{text(target)}">Continue to owner approvals</a>.</p></main></body></html>"""


def render(
    rows: list[dict[str, Any]] | None,
    active: list[str],
    number: int | None,
    shadow: bool,
    *,
    notice: str | None = None,
    expired: bool = False,
) -> str:
    if rows is None:
        reason = (
            "The owner session for this page expired or was not accepted."
            if expired
            else "This page has no owner session yet."
        )
        return shell(
            f"<p>{reason} Unlock the owner session in MatchForge Admin, open "
            "<strong>Approvals</strong> and select <strong>Manage owner passkeys</strong>. "
            "Admin passes the session here securely; opening this address directly "
            "cannot sign you in. To enroll a passkey without Admin or GitHub, run "
            "<code>make owner-auth-enroll</code> in your terminal.</p>"
        )
    banner = (
        "<p>Shadow verification is enabled. Signed passkey decisions do not release the gate.</p>"
        if shadow
        else ""
    )
    if notice:
        banner += f'<p role="alert" id="queue-notice">{text(notice)}</p>'
    row = next((item for item in rows if item["number"] == number), None)
    if row:
        listing = detail(row, bool(active))
    else:
        entries = "".join(
            f'<li><a href="{PAGE}?pr={text(item["number"])}">PR #{text(item["number"])} · '
            f"{text(item['title'])}</a> · {text(item['state'])}</li>"
            for item in rows
        )
        listing = (
            f"<ul>{entries}</ul>"
            if entries
            else "<p>The review queue is unavailable.</p>"
            if notice and not rows
            else "<p>No assessed high-risk pull requests.</p>"
        )
    return shell(
        f'{banner}<p id="feedback" role="status" aria-live="polite"></p>'
        f"{listing}{credentials(active)}"
    )
