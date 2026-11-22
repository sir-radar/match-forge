import Link from "next/link";

export const metadata = { title: "Approvals retired · MatchForge" };

// The PR approval queue is retired (Issues #446, #448, #463). The page stays
// so old bookmarks explain the current delivery policy instead of failing.
export default function Page() {
  return <div className="page sync-admin">
    <header className="page-heading"><div><h1>Approvals retired</h1></div></header>
    <p className="my-4">
      Pull requests no longer need an owner approval, passkey, SSH signature, review packet or review refresh.
      Merge a pull request with GitHub&apos;s <strong>Merge pull request</strong> button. The release agent then
      deploys the merged commit after its backup, migration, database and health checks.
    </p>
    <p className="my-4"><a href="https://github.com/sir-radar/match-forge/pulls">Open pull requests on GitHub</a></p>
    <p className="my-4"><Link href="/admin/releases">Deployment status</Link></p>
  </div>;
}
