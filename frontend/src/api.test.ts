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

describe("Stage 1B-1C API wrappers", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    vi.restoreAllMocks();
  });

  it("calls risk, harness, benchmark, promotion, and live canary routes with bearer auth", async () => {
    const {
      armLive,
      createRun,
      disarmLive,
      evaluatePromotion,
      fetchLiveStatus,
      fetchPromotions,
      fetchRiskEvents,
      fetchRiskStatus,
      fetchRuns,
      runBenchmark,
      setOperatorToken: setTok,
    } = await import("./api");

    setTok("op-secret");
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        success: true,
        data: {},
        meta: { request_id: "r", timestamp: "", next_cursor: null, has_more: null },
        error: null,
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await fetchRiskStatus();
    await fetchRiskEvents({ severity: "BLOCK", limit: 25 });
    await fetchRuns();
    await createRun({ mode: "BACKTEST", data_source: "SYNTHETIC", initial_cash: 100000, seed: 42, product: "MIS" });
    await runBenchmark({ data_source: "SYNTHETIC", products: ["MIS"], timeframe: "5m", price_basis: "ADJUSTED" });
    await evaluatePromotion("g-1", { backtest_run_id: "r-1" });
    await fetchPromotions();
    await fetchLiveStatus();
    await armLive({ proof_id: "p-1", capital_cap_inr: 25000 });
    await disarmLive();

    const urls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(urls).toContain("/api/v1/risk/status");
    expect(urls).toContain("/api/v1/risk/events?severity=BLOCK&limit=25");
    expect(urls).toContain("/api/v1/harness/runs");
    expect(urls).toContain("/api/v1/harness/benchmark");
    expect(urls).toContain("/api/v1/harness/genomes/g-1/evaluate-promotion");
    expect(urls).toContain("/api/v1/harness/promotions");
    expect(urls).toContain("/api/v1/live/status");
    expect(urls).toContain("/api/v1/live/arm");
    expect(urls).toContain("/api/v1/live/disarm");

    const armCall = fetchMock.mock.calls.find((c) => String(c[0]) === "/api/v1/live/arm");
    expect((armCall?.[1] as RequestInit | undefined)?.headers).toMatchObject({ Authorization: "Bearer op-secret" });
  });
});
