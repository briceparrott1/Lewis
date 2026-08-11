import { describe, expect, it, vi } from "vitest";
import { parseSSEChunk } from "./sse";

describe("parseSSEChunk", () => {
  it("parses complete frames and returns leftover partial", () => {
    const buf =
      'event: status\ndata: {"type":"status","text":"hi"}\n\n' +
      'event: result\ndata: {"type":"result","job":{"title":"FDE","url":"u"}}\n\n' +
      "event: done\ndata: {"; // partial
    const { events, rest } = parseSSEChunk(buf);
    expect(events.length).toBe(2);
    expect(events[0]).toMatchObject({ type: "status", text: "hi" });
    expect(events[1]).toMatchObject({ type: "result" });
    expect(rest).toBe("event: done\ndata: {");
  });

  it("returns no events when no complete frame yet", () => {
    const { events, rest } = parseSSEChunk("event: status\ndata: {");
    expect(events).toEqual([]);
    expect(rest).toContain("event: status");
  });
});

describe("streamChat", () => {
  it("posts to the configured API base", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_API_URL", "https://api.example.com");
    const fetchMock = vi.fn(async () => new Response(null, { status: 500 }));
    vi.stubGlobal("fetch", fetchMock);
    const { streamChat } = await import("./sse");
    await expect(
      streamChat({ message: "hi", conversation_id: "c1" }, () => {}),
    ).rejects.toThrow("chat 500");
    expect(fetchMock).toHaveBeenCalledWith(
      "https://api.example.com/api/chat",
      expect.objectContaining({ credentials: "include" }),
    );
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });
});
