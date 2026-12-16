import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TeamName } from "@/components/team-name";

describe("TeamName", () => {
  it("renders a circular league-position indicator immediately before the team name", () => {
    render(
      <TeamName
        team={{
          id: "t1",
          name: "Arsenal",
          crest_url: null,
          standing: { position: 2, label: "2nd in league standings", scope: "LEAGUE" },
        }}
      />,
    );
    const indicator = screen.getByTestId("team-standing-position");
    expect(indicator).toHaveTextContent("2");
    expect(indicator).toHaveAttribute("aria-label", "2nd in league standings");
    expect(indicator).toHaveAttribute("title", "2nd in league standings");
    expect(screen.getByText("Arsenal")).toBeVisible();
  });

  it("renders group-stage standings label", () => {
    render(
      <TeamName
        team={{
          id: "t2",
          name: "Inter",
          crest_url: null,
          standing: { position: 1, label: "1st in Group A standings", scope: "GROUP", group: "Group A" },
        }}
      />,
    );
    const indicator = screen.getByTestId("team-standing-position");
    expect(indicator).toHaveTextContent("1");
    expect(indicator).toHaveAttribute("aria-label", "1st in Group A standings");
  });

  it("renders historical at-kickoff standings label in title and aria-label", () => {
    render(
      <TeamName
        team={{
          id: "t2",
          name: "Inter",
          crest_url: null,
          standing: { position: 3, label: "3rd in league standings at kickoff", scope: "LEAGUE" },
        }}
      />,
    );
    const indicator = screen.getByTestId("team-standing-position");
    expect(indicator).toHaveTextContent("3");
    expect(indicator).toHaveAttribute("title", "3rd in league standings at kickoff");
    expect(indicator).toHaveAttribute("aria-label", "3rd in league standings at kickoff");
  });

  it("hides the indicator when standing is absent or invalid", () => {
    const { rerender } = render(<TeamName team={{ id: "t3", name: "Chelsea", crest_url: null }} />);
    expect(screen.queryByTestId("team-standing-position")).not.toBeInTheDocument();

    rerender(
      <TeamName
        team={{
          id: "t3",
          name: "Chelsea",
          crest_url: null,
          standing: { position: 0, label: "0th in league standings", scope: "LEAGUE" },
        }}
      />,
    );
    expect(screen.queryByTestId("team-standing-position")).not.toBeInTheDocument();
  });
});
