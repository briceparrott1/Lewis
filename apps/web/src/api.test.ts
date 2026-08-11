import { describe, expect, it, vi } from "vitest";
import { api } from "./api";

describe("api", () => {
  it("GET parses json and includes credentials", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ ok: true }), {
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const out = await api.get("/health");
    expect(out).toEqual({ ok: true });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/health",
      expect.objectContaining({ credentials: "include" }),
    );
    vi.unstubAllGlobals();
  });
});

describe("BASE", () => {
  // BASE is computed at module load, so each case needs a fresh module.
  it("falls back to /api when VITE_API_URL is unset", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_API_URL", undefined as unknown as string);
    const { BASE } = await import("./api");
    expect(BASE).toBe("/api");
    vi.unstubAllEnvs();
  });

  it("is absolute when VITE_API_URL is set", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_API_URL", "https://api.example.com");
    const { BASE } = await import("./api");
    expect(BASE).toBe("https://api.example.com/api");
    vi.unstubAllEnvs();
  });

  it("strips a trailing slash so the path doesn't double up", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_API_URL", "https://api.example.com/");
    const { BASE } = await import("./api");
    expect(BASE).toBe("https://api.example.com/api");
    vi.unstubAllEnvs();
  });

  it("strips multiple trailing slashes", async () => {
    vi.resetModules();
    vi.stubEnv("VITE_API_URL", "https://api.example.com//");
    const { BASE } = await import("./api");
    expect(BASE).toBe("https://api.example.com/api");
    vi.unstubAllEnvs();
  });
});
