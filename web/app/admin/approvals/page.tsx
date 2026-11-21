import Link from "next/link";
import { cookies } from "next/headers";
import { ApprovalRefresh } from "@/components/approval-refresh";
import { OwnerSessionProvider, OwnerSessionStatus } from "@/components/external-sources/owner-actions";
import { adminApprovalStatus } from "@/lib/admin-server";
import { OWNER_SESSION_COOKIE, ownerSessionExpiry } from "@/lib/owner-session";
import { APPROVAL_REPOSITORY, approvalStates, parseApprovalStatus, type ApprovalReview } from "@/lib/pr-approvals";

export const dynamic = "force-dynamic";
export const metadata = { title: "Approvals · MatchForge" };

const handoff = "/admin/api/approval-handoff";
const github = "https://github.com/" + APPROVAL_REPOSITORY;

const MESSAGES = {
  locked: "Unlock the owner session to view approval records. Select Load approvals and enter the owner credential.",
  expired: "The owner session expired. Select Load approvals to renew it.",
  rejected: "The approval service did not accept this owner session. It may have expired or the owner credential changed. Select Load approvals to renew it.",
  verifier: "The approval service could not reach the local API to verify the owner session. Check that the API is running.",
  unconfigured: "The protected approval service is not running at https://localhost:8443. Check that passkey approvals are configured and the delivery service is running.",
  untrusted: "The protected approval service's HTTPS certificate is not trusted by the Admin server. Add its certificate chain to the Next.js trust store.",
  unavailable: "The approval service is temporarily unavailable.",
  github: "GitHub is unavailable, so the review queue cannot be loaded and no PR decision can be recorded. Passkey enrollment and removal do not need GitHub: select Manage owner passkeys.",
} as const;
const HANDOFF: Record<string, string> = {
  locked: "Unlock the owner session first, then select Manage owner passkeys.",
  expired: "The owner session expired. Select Load approvals to renew it, then Manage owner passkeys.",
  rejected: "The protected approval service did not accept this owner session. Select Load approvals to renew it.",
  verifier: MESSAGES.verifier,
  unconfigured: MESSAGES.unconfigured,
  untrusted: MESSAGES.untrusted,
  unavailable: "The protected approval service could not open passkey management. Try again; if it persists run make owner-auth-doctor.",
  github: MESSAGES.unavailable,
};
const LOCKED = new Set(["locked", "expired", "rejected"]);

async function status(token: string | undefined, expired: boolean) {
  const result = await adminApprovalStatus(token, expired);
  if (result.kind !== "ok") {
    const error = result.kind === "github" && result.detail ? result.detail : MESSAGES[result.kind];
    return { error, locked: LOCKED.has(result.kind) };
  }
  try {
    return { data: parseApprovalStatus(result.body), locked: false, error: undefined };
  } catch {
    return { error: MESSAGES.unavailable, locked: false };
  }
}

export default async function Page({ searchParams }: { searchParams: Promise<{ state?: string; handoff?: string }> }) {
  const { state, handoff: failed } = await searchParams;
  const token = (await cookies()).get(OWNER_SESSION_COOKIE)?.value;
  const expiry = ownerSessionExpiry(token);
  const result = await status(expiry ? token : undefined, !!token && !expiry);
  const locked = !expiry || result.locked;
  return <OwnerSessionProvider key={locked ? "locked" : expiry} initialExpiry={locked ? null : expiry}>
    <div className="page sync-admin resolution-center">
      <header className="page-heading"><div><h1>Approvals</h1><OwnerSessionStatus /></div></header>
      <div className="flex flex-wrap items-center gap-3">
        <form method="post" action={handoff}>
          <button type="submit" className="secondary-button" disabled={locked}>Manage owner passkeys</button>
        </form>
        <ApprovalRefresh locked={locked} />
      </div>
      {failed && Object.hasOwn(HANDOFF, failed) && <p role="alert" className="my-4">{HANDOFF[failed]}</p>}
      <nav className="resolution-nav" aria-label="Approval status filter">
        <Link prefetch={false} href="/admin/approvals" aria-current={!state ? "page" : undefined}>All states</Link>
        {Object.entries(approvalStates).map(([key, label]) =>
          <Link prefetch={false} key={key} href={"/admin/approvals?state=" + key}
            aria-current={state === key ? "page" : undefined}>{label}</Link>)}
      </nav>
      <ApprovalResults result={result} state={state} />
    </div>
  </OwnerSessionProvider>;
}

function ApprovalResults({ result, state }: {
  result: Awaited<ReturnType<typeof status>>;
  state: string | undefined;
}) {
  if (!result.data) return <p role="status" className="my-4">{result.error}</p>;
  const reviews = state ? result.data.reviews.filter((review) => review.state === state) : result.data.reviews;
  return <>
    {result.data.shadow && <p className="my-4">Shadow verification is active. The delivery gate still uses SSH approval.</p>}
    {result.data.notice && <p role="status" className="my-4">{result.data.notice}</p>}
    {reviews.length ? <ApprovalList reviews={reviews} /> : <p className="my-4" role="status">
      {state ? <>No reviews match this status. <Link href="/admin/approvals">Clear filter</Link></>
        : "No assessed high-risk pull requests."}
    </p>}
  </>;
}

function ApprovalList({ reviews }: { reviews: ApprovalReview[] }) {
  return <ul className="my-4 grid gap-4">
    {reviews.map((review) => <li key={review.number} className="rounded-lg border border-current/20 p-4">
      <article aria-labelledby={"approval-title-" + review.number}>
        <h2 id={"approval-title-" + review.number} className="text-lg font-semibold">#{review.number} {review.title}</h2>
        <p>{APPROVAL_REPOSITORY} · {review.author} · High risk · {approvalStates[review.state]}</p>
        <dl className="my-3">
          <dt>Head</dt><dd className="break-all"><code>{review.head}</code></dd>
          {review.base && <><dt>Live main</dt><dd className="break-all"><code>{review.base}</code></dd></>}
          {review.gate && <><dt>CI and Follow-Up Gate</dt><dd className="break-words">{review.gate}</dd></>}
          {review.deployedAt && <><dt>Deployment recorded</dt><dd><time dateTime={review.deployedAt}>{review.deployedAt}</time></dd></>}
        </dl>
        <div className="flex flex-wrap gap-4">
          <form method="post" action={handoff}>
            <input type="hidden" name="pr" value={review.number} />
            <button type="submit" className="underline">Review changes</button>
          </form>
          <a href={github + "/pull/" + review.number + "/files"}>GitHub diff</a>
          {review.merge && <a href={github + "/commit/" + review.merge}>Merge commit</a>}
          {review.merge && <Link href="/admin/releases">Deployment status</Link>}
        </div>
      </article>
    </li>)}
  </ul>;
}
