import type { RankedJob, SavedJob } from "../types";

export function JobCard({
  job, action, onAction, busy,
}: {
  job: RankedJob | SavedJob;
  action: "save" | "unsave";
  onAction: () => void;
  busy?: boolean;
}) {
  return (
    <div className="rounded-bubble border border-border bg-surface p-4 shadow-soft">
      {/* No score badge: the matcher's score is a small, sometimes negative
          sum of facet weights, not the 0-100 rating this badge was built for.
          `reason` says why the job is here in words the user can act on. */}
      <div>
        <a href={job.url} target="_blank" rel="noreferrer"
          className="font-semibold text-accent hover:underline">{job.title}</a>
        <p className="text-sm text-muted">
          {job.company}{job.location ? ` · ${job.location}` : ""}
        </p>
      </div>
      {job.reason && <p className="mt-2 text-sm text-fg">{job.reason}</p>}
      <button onClick={onAction} disabled={busy}
        className="mt-3 rounded-lg border border-border px-3 py-1 text-sm text-fg hover:bg-page">
        {action === "save" ? "Save" : "Remove"}
      </button>
    </div>
  );
}
