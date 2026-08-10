import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { JobCard } from "./JobCard";

// Mirrors a real matcher result as it reaches the SPA (graph._for_client):
// a fractional score and a reason derived from the match record.
const JOB = {
  source: "greenhouse",
  company: "Ramp",
  title: "FDE",
  location: "San Francisco",
  url: "https://x",
  score: 9.5,
  reason: "Matches on role, location.",
};

it("renders job and fires onAction on Save", async () => {
  const onAction = vi.fn();
  render(<JobCard action="save" onAction={onAction} job={JOB} />);
  expect(screen.getByText("FDE")).toBeInTheDocument();
  expect(screen.getByText(/San Francisco/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /save/i }));
  expect(onAction).toHaveBeenCalledOnce();
});

it("shows the match reason and not the raw score", () => {
  render(<JobCard action="save" onAction={vi.fn()} job={JOB} />);
  expect(screen.getByText("Matches on role, location.")).toBeInTheDocument();
  expect(screen.queryByText("9.5")).not.toBeInTheDocument();
});
