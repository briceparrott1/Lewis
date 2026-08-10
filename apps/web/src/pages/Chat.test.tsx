import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Chat } from "./Chat";
import type { ChatEvent, Profile } from "../types";

vi.mock("../lib/sse", () => ({
  streamChat: vi.fn(),
}));

import { streamChat } from "../lib/sse";

function stubProfileFetch(overrides: Partial<Profile> = {}) {
  const body: Profile = {
    name: null,
    resume_text: "resume",
    raw_prefs_text: null,
    structured_prefs: {},
    ...overrides,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(body), {
      headers: { "content-type": "application/json" },
    })),
  );
}

function renderChat(profileOverrides: Partial<Profile> = {}) {
  stubProfileFetch(profileOverrides);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter><Chat /></MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function sendMessage(text: string) {
  await userEvent.type(screen.getByPlaceholderText(/new grad/i), text);
  await userEvent.click(screen.getByRole("button", { name: /send/i }));
}

describe("Chat", () => {
  it("shows a spinner and real status text while busy", async () => {
    let resolveStream!: () => void;
    vi.mocked(streamChat).mockImplementation(
      (_body: unknown, onEvent: (e: ChatEvent) => void) =>
        new Promise<void>((resolve) => {
          onEvent({ type: "status", text: "Reading your resume and preferences…" });
          resolveStream = resolve;
        }),
    );
    renderChat();
    await sendMessage("FDE in SF");
    expect(await screen.findByRole("status", { name: /loading/i })).toBeInTheDocument();
    expect(screen.getByText("Reading your resume and preferences…")).toBeInTheDocument();
    await act(async () => {
      resolveStream();
    });
  });

  it("renders the narrative paragraph and compact job list on results", async () => {
    vi.mocked(streamChat).mockImplementation(
      async (_body: unknown, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "narrative", text: "Hey Brice, I found 1 great match." });
        onEvent({
          type: "result",
          job: {
            source: "greenhouse", company: "Ramp", title: "FDE", location: "San Francisco",
            url: "https://x", score: 9.5, reason: "Matches on role, location.",
          },
        });
        onEvent({ type: "done", count: 1 });
      },
    );
    renderChat();
    await sendMessage("FDE in SF");
    expect(await screen.findByText("Hey Brice, I found 1 great match.")).toBeInTheDocument();
    expect(screen.getByText("FDE")).toBeInTheDocument();
    // The location comes off the result event, not a lookup — it rendered
    // blank for the whole branch because the backend was sending
    // `location_city` and this row reads `location`.
    expect(screen.getByText(/San Francisco/)).toBeInTheDocument();
  });

  it("posts a result to /api/jobs with the fields SavedJobIn requires", async () => {
    vi.mocked(streamChat).mockImplementation(
      async (_body: unknown, onEvent: (e: ChatEvent) => void) => {
        onEvent({
          type: "result",
          job: {
            source: "greenhouse", company: "Ramp", title: "FDE", location: "San Francisco",
            url: "https://x", score: 9.5, reason: "Matches on role, location.",
          },
        });
        onEvent({ type: "done", count: 1 });
      },
    );
    renderChat();
    await sendMessage("FDE in SF");
    await userEvent.click(await screen.findByRole("button", { name: /save/i }));

    const post = vi.mocked(fetch).mock.calls.find(
      ([, init]) => (init as RequestInit | undefined)?.method === "POST",
    );
    expect(post).toBeDefined();
    expect(post![0]).toContain("/api/jobs");
    const body = JSON.parse((post![1] as RequestInit).body as string);
    // Every one of these 422'd or rendered blank at some point on this branch.
    expect(body.source).toBe("greenhouse");
    expect(body.location).toBe("San Francisco");
    expect(body.score).toBe(9.5);
    expect(body.reason).toBe("Matches on role, location.");
  });

  it("does not also show the synthesized fallback count when a real narrative arrived", async () => {
    vi.mocked(streamChat).mockImplementation(
      async (_body: unknown, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "narrative", text: "Hey Brice, I found 1 great match." });
        onEvent({
          type: "result",
          job: {
            source: "greenhouse", company: "Ramp", title: "FDE", location: "San Francisco",
            url: "https://x", score: 9.5, reason: "Matches on role, location.",
          },
        });
        onEvent({ type: "done", count: 1 });
      },
    );
    renderChat();
    await sendMessage("FDE in SF");
    expect(await screen.findByText("Hey Brice, I found 1 great match.")).toBeInTheDocument();
    expect(screen.queryByText(/^Found \d+ role/)).not.toBeInTheDocument();
  });

  it("hides the spinner/ticker as soon as narrative arrives, before the stream resolves", async () => {
    let resolveStream!: () => void;
    vi.mocked(streamChat).mockImplementation(
      (_body: unknown, onEvent: (e: ChatEvent) => void) =>
        new Promise<void>((resolve) => {
          onEvent({ type: "narrative", text: "Hey, done already." });
          resolveStream = resolve;
        }),
    );
    renderChat();
    await sendMessage("FDE in SF");
    expect(await screen.findByText("Hey, done already.")).toBeInTheDocument();
    // streamChat's promise is still pending (busy is still true), but the
    // spinner/ticker must already be gone because narrative has landed.
    expect(screen.queryByRole("status", { name: /loading/i })).not.toBeInTheDocument();
    await act(async () => {
      resolveStream();
    });
  });

  it("falls back to a plain count if done arrives with no narrative", async () => {
    vi.mocked(streamChat).mockImplementation(
      async (_body: unknown, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "done", count: 0 });
      },
    );
    renderChat();
    await sendMessage("anything");
    expect(await screen.findByText("Found 0 roles.")).toBeInTheDocument();
  });

  it("does not show a synthesized 'Found N roles' fallback after a clarify turn", async () => {
    vi.mocked(streamChat).mockImplementation(
      async (_body: unknown, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "clarify", question: "What city are you looking in?" });
        onEvent({ type: "done", count: 0 });
      },
    );
    renderChat();
    await sendMessage("anything");
    expect(
      await screen.findByText("What city are you looking in?"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/^Found \d+ role/)).not.toBeInTheDocument();
  });

  it("shows the backend's no-results narrative when provided", async () => {
    vi.mocked(streamChat).mockImplementation(
      async (_body: unknown, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "narrative", text: "I didn't find any roles matching that this time." });
        onEvent({ type: "done", count: 0 });
      },
    );
    renderChat();
    await sendMessage("anything");
    expect(
      await screen.findByText("I didn't find any roles matching that this time."),
    ).toBeInTheDocument();
  });

  it("shows a personalized greeting for a returning user with known preferences", async () => {
    renderChat({ name: "Brice", structured_prefs: { role_keywords: ["FDE"], locations: ["SF"] } });
    expect(
      await screen.findByText(/Last time you were looking for FDE in SF/),
    ).toBeInTheDocument();
  });

  it("shows a generic prompt for a new user with no stored preferences, with no LLM call", async () => {
    renderChat();
    expect(
      await screen.findByText(/Tell me what kind of role you're looking for/),
    ).toBeInTheDocument();
    expect(streamChat).not.toHaveBeenCalled();
  });

  it("renders narrative text incrementally as delta events arrive, then reconciles to the final text", async () => {
    vi.mocked(streamChat).mockImplementation(
      async (_body: unknown, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "narrative_delta", text: "Hey " });
        onEvent({ type: "narrative_delta", text: "Brice, " });
        onEvent({ type: "narrative", text: "Hey Brice, I found 1 great match." });
        onEvent({
          type: "result",
          job: {
            source: "greenhouse", company: "Ramp", title: "FDE", location: "San Francisco",
            url: "https://x", score: 9.5, reason: "Matches on role, location.",
          },
        });
        onEvent({ type: "done", count: 1 });
      },
    );
    renderChat();
    await sendMessage("FDE in SF");
    expect(
      await screen.findByText("Hey Brice, I found 1 great match."),
    ).toBeInTheDocument();
  });

  it("hides the spinner/ticker as soon as the first narrative delta arrives", async () => {
    let resolveStream!: () => void;
    vi.mocked(streamChat).mockImplementation(
      (_body: unknown, onEvent: (e: ChatEvent) => void) =>
        new Promise<void>((resolve) => {
          onEvent({ type: "narrative_delta", text: "Hey, " });
          resolveStream = resolve;
        }),
    );
    renderChat();
    await sendMessage("FDE in SF");
    // Matcher has no trailing space: testing-library's default normalizer
    // trims the DOM node's text before comparing, but does not trim the
    // matcher string itself, so "Hey, " (with the trailing space the delta
    // chunk actually contains) would never match the trimmed "Hey," text.
    expect(await screen.findByText("Hey,")).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: /loading/i })).not.toBeInTheDocument();
    await act(async () => {
      resolveStream();
    });
  });

  it("invalidates the profile cache after a chat turn completes, so a later greeting can pick up newly learned prefs", async () => {
    vi.mocked(streamChat).mockImplementation(
      async (_body: unknown, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "narrative", text: "Got it, noted." });
        onEvent({ type: "done", count: 0 });
      },
    );
    renderChat();
    // Wait for the initial greeting so the first /profile fetch has resolved.
    await screen.findByText(/Tell me what kind of role you're looking for/);
    const fetchMock = vi.mocked(fetch);
    const callsBefore = fetchMock.mock.calls.length;
    await sendMessage("FDE in SF");
    await screen.findByText("Got it, noted.");
    await waitFor(() => {
      expect(fetchMock.mock.calls.length).toBeGreaterThan(callsBefore);
    });
  });

  it("streams a clarify reply incrementally", async () => {
    vi.mocked(streamChat).mockImplementation(
      async (_body: unknown, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "clarify_delta", text: "Hey! " });
        onEvent({ type: "clarify_delta", text: "Where are you looking?" });
        onEvent({ type: "clarify", question: "Hey! Where are you looking?" });
        onEvent({ type: "done", count: 0 });
      },
    );
    renderChat();
    await sendMessage("hi");
    expect(await screen.findByText("Hey! Where are you looking?")).toBeInTheDocument();
  });
});
