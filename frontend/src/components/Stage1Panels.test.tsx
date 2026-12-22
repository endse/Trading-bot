import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HarnessRunsPanel } from "./HarnessRunsPanel";
import { LiveCanaryPanel } from "./LiveCanaryPanel";
import { PromotionScorecardPanel } from "./PromotionScorecardPanel";
import { RiskAuditPanel } from "./RiskAuditPanel";

function okEnvelope(data: unknown) {
  return {
    ok: true,
    status: 200,
    json: async () => ({
      success: true,
      data,
      meta: { request_id: "req_test", timestamp: "", next_cursor: null, has_more: null },
      error: null,
    }),
  };
}

describe("Stage 1B-1C Operator Cockpit Panels", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders RiskAuditPanel with hard limits and severity filter", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (url.includes("/api/v1/risk/status")) {
          return okEnvelope({
            timestamp: "2026-12-22T05:00:00Z",
            session: {
              phase: "CONTINUOUS_ACTIVE",
              ist_date: "2026-12-22",
              ist_time: "10:30:00",
              is_trading_day: true,
              mis_entry_allowed: true,
              cnc_entry_allowed: true,
              mis_force_flatten: false,
              cas_window_active: false,
            },
            kill_switch: { active: false, reason: "ok", updated_at: null, source: "operator" },
            active_bot_halts: [],
            hard_limits: {
              min_cash_reserve_inr: "500.00",
              max_leverage: "1.0",
              daily_loss_halt_pct: 0.01,
              drawdown_degrade_pct: 0.03,
              drawdown_hard_halt_pct: 0.05,
              cppi_floor_ratio: 0.95,
              min_edge_to_cost_ratio: "3.0",
              max_orders_per_sec: 5,
              max_trades_per_day: 25,
            },
          });
        }
        return okEnvelope([
          {
            severity: "BLOCK",
            rule_code: "INSUFFICIENT_EDGE",
            decision: "REJECTED",
            symbol: "RELIANCE",
            reason: "edge < 3.0x RT cost",
            event_ts: "2026-12-22T05:00:00Z",
          },
        ]);
      })
    );

    render(<RiskAuditPanel />);
    await waitFor(() => expect(screen.getByText(/INSUFFICIENT_EDGE/)).toBeTruthy());
    expect(screen.getByText(/₹500.00/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "CRITICAL_HALT" })).toBeTruthy();
    expect(window.localStorage.length).toBe(0);
  });

  it("renders HarnessRunsPanel baseline selector and benchmark trigger", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (url.includes("/api/v1/harness/genomes")) {
          return okEnvelope([
            {
              genome_id: "g-1",
              name: "VWAP Reversion Baseline",
              generation: 0,
              compiled_policy_version: "v1_ohlcv",
              product: "MIS",
              symbols: ["RELIANCE"],
              primary_family: "vwap_reversion",
              entry_threshold: 1.0,
              niche_target: { regime: "MEANREV_LOWVOL", horizon_class: "MIS_5M", turnover_bin: "MEDIUM" },
            },
          ]);
        }
        if (url.includes("/api/v1/harness/benchmark/latest")) {
          return okEnvelope(null);
        }
        return okEnvelope([]);
      })
    );

    render(<HarnessRunsPanel />);
    await waitFor(() => expect(screen.getByText(/VWAP Reversion Baseline/)).toBeTruthy());
    expect(screen.getByRole("button", { name: /Run 5-Baseline Benchmark/i })).toBeTruthy();
  });

  it("renders PromotionScorecardPanel and LiveCanaryPanel 4-lock badges with hold-to-confirm controls", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (url.includes("/api/v1/harness/genomes")) {
          return okEnvelope([
            {
              genome_id: "g-1",
              name: "VWAP Reversion Baseline",
              generation: 0,
              compiled_policy_version: "v1_ohlcv",
              product: "MIS",
              symbols: ["RELIANCE"],
              primary_family: "vwap_reversion",
              entry_threshold: 1.0,
              niche_target: { regime: "MEANREV_LOWVOL", horizon_class: "MIS_5M", turnover_bin: "MEDIUM" },
            },
          ]);
        }
        if (url.includes("/api/v1/harness/promotions")) {
          return okEnvelope([]);
        }
        return okEnvelope({
          live_trading_enabled: false,
          live_capital_cap_inr: "0.0",
          kill_switch: { active: false, reason: "ok", updated_at: null, source: "operator" },
          unlock: {
            all_locks_open: false,
            locks: {
              ENV_LIVE_TRADING_ENABLED: false,
              ENV_CAPITAL_CAP: false,
              REDIS_LIVE_UNLOCK_LEASE: false,
              MODE_AND_PROMOTION_PROOF: false,
            },
            missing_locks: [
              "ENV_LIVE_TRADING_ENABLED",
              "ENV_CAPITAL_CAP",
              "REDIS_LIVE_UNLOCK_LEASE",
              "MODE_AND_PROMOTION_PROOF",
            ],
            effective_capital_cap_inr: "0.00",
            lease_expires_at: null,
            proof_id: null,
          },
          canary_states: [],
          last_reconciliation: null,
          stored_proofs_count: 0,
        });
      })
    );

    render(
      <>
        <PromotionScorecardPanel />
        <LiveCanaryPanel />
      </>
    );
    await waitFor(() => expect(screen.getByText(/0\/4 Locks Open/)).toBeTruthy());
    expect(screen.getByText(/ENV_LIVE_TRADING_ENABLED: LOCKED/)).toBeTruthy();
    expect(screen.getByText(/HOLD TO ARM \(1\.2s\)/)).toBeTruthy();
    expect(screen.getByText(/HOLD TO DISARM \(1\.2s\)/)).toBeTruthy();
    expect(window.localStorage.length).toBe(0);
  });
});
