import type { Team, TeamStanding } from "@/lib/contracts";

export function TeamPositionIndicator({ standing }: { standing?: TeamStanding | null }) {
  if (!standing || !Number.isInteger(standing.position) || standing.position <= 0) {
    return null;
  }
  return (
    <span
      className="team-rank"
      data-testid="team-standing-position"
      title={standing.label}
      aria-label={standing.label}
    >
      {standing.position}
    </span>
  );
}

export function TeamName({ team, className }: { team: Team; className?: string }) {
  return (
    <span className="team-name-inline">
      <TeamPositionIndicator standing={team.standing} />
      <span className={className ? `team-name-text ${className}` : "team-name-text"}>{team.name}</span>
    </span>
  );
}
