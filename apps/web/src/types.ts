export interface User {
  id: string;
  email: string;
}

export interface Profile {
  name: string | null;
  resume_text: string | null;
  raw_prefs_text: string | null;
  structured_prefs: Record<string, unknown>;
}

// A chat result as it arrives on the wire, produced by the API's
// graph._for_client: `location` is derived from the job's location_city and
// `reason` from its match record. The same object is POSTed back to
// /api/jobs, so these names have to keep matching SavedJobIn.
export interface RankedJob {
  source: string;
  company: string;
  title: string;
  location: string | null;
  url: string;
  score?: number;
  reason?: string;
}

export interface SavedJob extends RankedJob {
  id: string;
  saved_at: string;
}

export type ChatEvent =
  | { type: "status"; text: string }
  | { type: "clarify_delta"; text: string }
  | { type: "clarify"; question: string }
  | { type: "narrative_delta"; text: string }
  | { type: "narrative"; text: string }
  | { type: "result"; job: RankedJob }
  | { type: "done"; count: number };
