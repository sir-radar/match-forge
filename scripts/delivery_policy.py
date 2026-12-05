"""The one current PR delivery policy (Issues #446, #448 and #463).

Coding agents implement, test, open and merge their validated PR (owner directive
of 28 November 2026); the owner may also use the Merge pull request button. The
release agent deploys the merged commit after its technical backup, migration,
database and health checks. There is no
owner approval, passkey, SSH signature, review packet or review refresh.

Every next-step message from the retired PR controller and owner tools uses
these strings, so none of them can ask for a retired command again.
"""

MERGE_ON_GITHUB = (
    "The coding agent merges the validated PR with make agent-merge PR=<n> "
    "(gh pr merge --merge after its delivery-mode check); no owner "
    "approval, passkey, review packet or review refresh is needed (Issues #446, #448)."
)
CONFLICT_REPAIR = (
    "PR author: fetch main, resolve only the conflicts, run focused tests and push normally."
)
RETIRED_COMMAND = (
    "{command} is retired and does nothing (Issue #463). "
    + MERGE_ON_GITHUB
    + " The release agent deploys the merged commit after its safety checks."
)
