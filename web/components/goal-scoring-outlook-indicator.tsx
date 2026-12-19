"use client";

import { useId, useState, type KeyboardEvent, type MouseEvent } from "react";
import type { FixtureGoalScoringOutlook } from "@/lib/contracts";

function formatPct(value: number) {
  return `${Math.round(value * 100)}%`;
}

function outlookHeading(outlook: FixtureGoalScoringOutlook, hasProbabilities: boolean) {
  if (outlook.direction === "OVER_2_5") return "Goal-scoring outlook: High";
  if (outlook.direction === "UNDER_2_5") return "Goal-scoring outlook: Low";
  return hasProbabilities ? "Goal-scoring outlook: Neutral" : "Goal-scoring outlook: Unavailable";
}

function outlookAriaLabel(outlook: FixtureGoalScoringOutlook, hasProbabilities: boolean) {
  if (outlook.direction === "OVER_2_5") return "Goal-scoring outlook: Over 2.5 goals lean";
  if (outlook.direction === "UNDER_2_5") return "Goal-scoring outlook: Under 2.5 goals lean";
  return hasProbabilities
    ? "Goal-scoring outlook: Neutral (no clear Over/Under 2.5 lean)"
    : "Goal-scoring outlook: Unavailable";
}

function FootballIcon({ rolling }: { rolling: boolean }) {
  return (
    <svg
      aria-hidden="true"
      className={`goal-outlook-ball${rolling ? " is-rolling" : ""}`}
      data-testid="goal-scoring-outlook-ball"
      data-rolling={rolling ? "true" : "false"}
      viewBox="0 0 24 24"
      width="12"
      height="12"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <circle cx="12" cy="12" r="9.5" />
      <polygon points="12,7.2 15.8,9.9 14.3,14.3 9.7,14.3 8.2,9.9" fill="currentColor" stroke="none" />
      <path d="M12 2.5V7.2M20.6 8.3l-4.8 1.6M17.3 19.3l-3-5M6.7 19.3l3-5M3.4 8.3l4.8 1.6" />
    </svg>
  );
}

function DirectionArrow({ direction }: { direction: "OVER_2_5" | "UNDER_2_5" }) {
  const isUp = direction === "OVER_2_5";
  return (
    <svg
      aria-hidden="true"
      className="goal-outlook-arrow"
      data-testid="goal-scoring-outlook-arrow"
      data-direction={isUp ? "up" : "down"}
      viewBox="0 0 12 12"
      width="10"
      height="10"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.1"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {isUp ? (
        <path d="M6 10V2M2.5 5.5L6 2l3.5 3.5" />
      ) : (
        <path d="M6 2v8M2.5 6.5L6 10l3.5-3.5" />
      )}
    </svg>
  );
}

export function GoalScoringOutlookIndicator({ outlook }: { outlook: FixtureGoalScoringOutlook }) {
  const [open, setOpen] = useState(false);
  const tooltipId = useId();

  const over25 = outlook.over_2_5_probability;
  const under25 = outlook.under_2_5_probability;
  const over35 = outlook.over_3_5_probability;
  const expectedTotal = outlook.expected_total_goals;
  const hasProbabilities = typeof over25 === "number" && typeof under25 === "number";
  const isOver = outlook.direction === "OVER_2_5";
  const isUnder = outlook.direction === "UNDER_2_5";
  const isDirectional = isOver || isUnder;
  const stateClass = isOver ? "is-over" : isUnder ? "is-under" : "is-neutral";
  const heading = outlookHeading(outlook, hasProbabilities);
  const ariaLabel = outlookAriaLabel(outlook, hasProbabilities);

  const handleToggle = (event: MouseEvent<HTMLSpanElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setOpen((current) => !current);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLSpanElement>) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      setOpen(false);
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      event.stopPropagation();
      setOpen((current) => !current);
    }
  };

  const confidencePct = Math.round(outlook.confidence_threshold * 100);

  return (
    <span
      className="goal-outlook-wrap"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      <span
        className={`goal-outlook-indicator ${stateClass}`}
        data-testid="goal-scoring-outlook-indicator"
        data-outlook-direction={outlook.direction}
        role="status"
        tabIndex={0}
        aria-label={ariaLabel}
        aria-describedby={open ? tooltipId : undefined}
        title={ariaLabel}
        onClick={handleToggle}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={handleKeyDown}
      >
        {isDirectional && <DirectionArrow direction={outlook.direction as "OVER_2_5" | "UNDER_2_5"} />}
        <FootballIcon rolling={isDirectional} />
      </span>

      {open && (
        <span
          id={tooltipId}
          role="tooltip"
          className="goal-outlook-tooltip"
          data-testid="goal-scoring-outlook-tooltip"
          onClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
          }}
        >
          <span className="goal-outlook-tooltip-title">{heading}</span>
          {hasProbabilities ? (
            <span className="goal-outlook-tooltip-rows">
              <span className="goal-outlook-tooltip-row">
                <span>Over 2.5 probability</span>
                <b>{formatPct(over25)}</b>
              </span>
              <span className="goal-outlook-tooltip-row">
                <span>Under 2.5 probability</span>
                <b>{formatPct(under25)}</b>
              </span>
              {typeof over35 === "number" && (
                <span className="goal-outlook-tooltip-row">
                  <span>Over 3.5 probability</span>
                  <b>{formatPct(over35)}</b>
                </span>
              )}
              {typeof expectedTotal === "number" && (
                <span className="goal-outlook-tooltip-row">
                  <span>Expected total goals</span>
                  <b>{expectedTotal.toFixed(1)}</b>
                </span>
              )}
            </span>
          ) : (
            <span className="goal-outlook-tooltip-note">
              {outlook.unavailable_reason === "FIXTURE_INACTIVE"
                ? "Pre-match outlook is withheld for postponed, cancelled, or abandoned fixtures."
                : "Sufficient pre-match goal distribution data is unavailable for this fixture."}
            </span>
          )}
          <span className="goal-outlook-tooltip-note">
            Primary direction uses the 2.5-goal threshold (≥{confidencePct}% probability). Over 3.5 indicates additional high-scoring potential.
          </span>
        </span>
      )}
    </span>
  );
}
