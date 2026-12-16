"use client";

import { useEffect, useId, useRef, useState } from "react";
import type { FormMatch, FormWindow } from "@/lib/contracts";

const FORM_FLAG_TEXT: Record<string, string> = {
  STALE: "Oldest match is more than 180 days before kickoff",
  RESULT_PENDING: "A later match has no result yet",
  UNQUALIFIED_RESULT: "Includes results not yet qualified as history",
  ORDER_AMBIGUOUS: "Same-day matches; order uncertain",
  AWARDED_INCLUDED: "Includes awarded results",
  SCORE_CONFLICT: "Official and on-field scores disagree",
};

function formatMatchDate(value: string): string {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value.slice(0, 10);
  return new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(parsed);
}

function pairText(home: number | null | undefined, away: number | null | undefined): string {
  if (home === null || home === undefined || away === null || away === undefined) return "—";
  return `${home}–${away}`;
}

function totalText(home: number | null | undefined, away: number | null | undefined): string {
  if (home === null || home === undefined || away === null || away === undefined) return "—";
  return String(home + away);
}

function matchTeams(teamName: string, match: FormMatch): { homeTeam: string; awayTeam: string; ftHome: number; ftAway: number } {
  if (match.venue === "HOME") {
    return {
      homeTeam: teamName,
      awayTeam: match.opponent,
      ftHome: match.goals_for,
      ftAway: match.goals_against,
    };
  }
  return {
    homeTeam: match.opponent,
    awayTeam: teamName,
    ftHome: match.goals_against,
    ftAway: match.goals_for,
  };
}

export function formMatchKey(match: FormMatch, index: number): string {
  return [
    match.fixture_id ?? "",
    match.kickoff_at,
    match.opponent,
    match.venue,
    match.goals_for,
    match.goals_against,
    match.result,
    index,
  ].join("|");
}

export function formSymbolLabel(teamName: string, match: FormMatch): string {
  const { ftHome, ftAway } = matchTeams(teamName, match);
  const venueWord = match.venue === "HOME" ? "vs" : "at";
  const awarded = match.result_class && match.result_class !== "PLAYED" ? ", awarded" : "";
  return `${match.result} ${ftHome}–${ftAway} (${match.venue === "HOME" ? "H" : "A"}) ${venueWord} ${match.opponent}, ${match.kickoff_at.slice(0, 10)}${awarded}`;
}

export function RecentForm({
  name,
  subjectTeam,
  values,
  placeholder = "No qualified match history",
  window = null,
}: {
  name: string;
  subjectTeam?: string;
  values: FormMatch[] | null;
  placeholder?: string;
  window?: FormWindow | null;
}) {
  const teamLabel = subjectTeam ?? name;
  const [openKey, setOpenKey] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (openKey === null) return;
    const onPointerDown = (event: PointerEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpenKey(null);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpenKey(null);
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [openKey]);

  const notes = window
    ? window.flags.filter((flag) => FORM_FLAG_TEXT[flag]).map((flag) => FORM_FLAG_TEXT[flag])
    : [];
  if (window && window.coverage === "PARTIAL") {
    notes.unshift(`Only ${window.actual} of ${window.requested} results available`);
  }

  return (
    <div className="team-form" ref={containerRef}>
      <span className="team-form-label">{name}</span>
      <div className="team-form-tiles">
        {values?.length ? (
          values.map((match, index) => {
            const key = formMatchKey(match, index);
            return (
              <RecentFormTile
                key={key}
                itemKey={key}
                teamName={teamLabel}
                match={match}
                open={openKey === key}
                onOpen={() => setOpenKey(key)}
                onClose={() => setOpenKey((current) => (current === key ? null : current))}
                onToggle={() => setOpenKey((current) => (current === key ? null : key))}
              />
            );
          })
        ) : (
          <small>{placeholder}</small>
        )}
      </div>
      {window && values?.length && notes.length > 0 ? (
        <details className="form-details">
          <summary>Form notes ({notes.length})</summary>
          <ul>
            {notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function RecentFormTile({
  itemKey,
  teamName,
  match,
  open,
  onOpen,
  onClose,
  onToggle,
}: {
  itemKey: string;
  teamName: string;
  match: FormMatch;
  open: boolean;
  onOpen: () => void;
  onClose: () => void;
  onToggle: () => void;
}) {
  const popoverId = useId();
  const { homeTeam, awayTeam, ftHome, ftAway } = matchTeams(teamName, match);
  const venueCode = match.venue === "HOME" ? "H" : "A";
  const awarded = Boolean(match.result_class && match.result_class !== "PLAYED");
  const ariaLabel = formSymbolLabel(teamName, match);

  return (
    <div
      className="form-tile-wrap"
      data-form-key={itemKey}
      onMouseEnter={onOpen}
      onMouseLeave={onClose}
    >
      <button
        type="button"
        className={`form-tile ${match.result}`}
        aria-label={ariaLabel}
        aria-expanded={open}
        aria-controls={open ? popoverId : undefined}
        data-result={match.result}
        data-venue={venueCode}
        data-awarded={awarded ? "true" : undefined}
        onFocus={onOpen}
        onBlur={(event) => {
          const next = event.relatedTarget as Node | null;
          if (!event.currentTarget.parentElement?.contains(next)) onClose();
        }}
        onClick={onToggle}
      >
        <span className="form-tile-venue" aria-hidden="true">
          {venueCode}
        </span>
        <span className="form-tile-score">
          {ftHome}–{ftAway}
          {awarded ? "*" : ""}
        </span>
      </button>

      {open && (
        <div
          id={popoverId}
          role="dialog"
          aria-label={`Match details: ${homeTeam} vs ${awayTeam}`}
          className="form-popover"
        >
          <div className="form-popover-header">
            <time dateTime={match.kickoff_at}>{formatMatchDate(match.kickoff_at)}</time>
            <span className={`form-popover-result ${match.result}`}>
              {match.result} · {venueCode}
            </span>
          </div>
          <div className="form-popover-teams">
            <span className={match.venue === "HOME" ? "is-subject" : ""}>{homeTeam}</span>
            <span className="vs">vs</span>
            <span className={match.venue === "AWAY" ? "is-subject" : ""}>{awayTeam}</span>
          </div>
          <dl className="form-popover-stats">
            <div>
              <dt>FT Score</dt>
              <dd>
                {ftHome}–{ftAway}
                {awarded ? " (awarded)" : ""}
              </dd>
            </div>
            <div>
              <dt>HT Score</dt>
              <dd>{pairText(match.ht_home_goals, match.ht_away_goals)}</dd>
            </div>
            <div>
              <dt>HT Corners</dt>
              <dd>{pairText(match.ht_home_corners, match.ht_away_corners)}</dd>
            </div>
            <div>
              <dt>FT Corners</dt>
              <dd>{pairText(match.ft_home_corners, match.ft_away_corners)}</dd>
            </div>
            <div>
              <dt>Total Corners</dt>
              <dd>{totalText(match.ft_home_corners, match.ft_away_corners)}</dd>
            </div>
            <div>
              <dt>Yellow Cards</dt>
              <dd>{pairText(match.home_yellow_cards, match.away_yellow_cards)}</dd>
            </div>
            <div>
              <dt>Red Cards</dt>
              <dd>{pairText(match.home_red_cards, match.away_red_cards)}</dd>
            </div>
          </dl>
          {match.verification === "CANONICAL_RESULT" && (
            <p className="form-popover-note">Canonical result (not yet qualified history)</p>
          )}
        </div>
      )}
    </div>
  );
}
