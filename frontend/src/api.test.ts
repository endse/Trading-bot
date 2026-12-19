import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchHealth, getOperatorToken, setOperatorToken } from "./api";

describe("operator token storage isolation", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("stores trimmed token in sessionStorage only and never localStorage", () => {
    setOperatorToken("  secret-token-123  ");
    expect(getOperatorToken()).toBe("secret-token-123");
    expect(window.sessionStorage.getItem("tradingbot_operator_token")).toBe("secret-token-123");
    expect(window.localStorage.getItem("tradingbot_operator_token")).toBeNull();
  });

  it("clears token when set to blank string", () => {
    setOperatorToken("abc");
    expect(getOperatorToken()).toBe("abc");
    setOperatorToken("   ");
    expect(getOperatorToken()).toBe("");
    expect(window.sessionStorage.getItem("tradingbot_operator_token")).toBeNull();
  });
});

describe("ApiEnvelope request error handling", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("returns envelope data on success", async () => {
    const mockHealth = {
      status: "ok",
      timestamp: "2026-12-19T00:00:00Z",
      app_env: "test",
      redis: true,
      postgres: true,
      pool_stats: {},
    };
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => ({
          success: true,
          data: mockHealth,
          meta: { request_id: "req_1", timestamp: "", next_cursor: null, has_more: null },
          error: null,
        }),
      }),
    );

    const data = await fetchHealth();
    expect(data).toEqual(mockHealth);
  });

  it("throws formatted error code and message when envelope fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: async () => ({
          success: false,
          data: null,
          meta: { request_id: "req_2", timestamp: "", next_cursor: null, has_more: null },
          error: { code: "UNAUTHORIZED", message: "Missing bearer token" },
        }),
      }),
    );

    await expect(fetchHealth()).rejects.toThrow("UNAUTHORIZED: Missing bearer token");
  });
});
