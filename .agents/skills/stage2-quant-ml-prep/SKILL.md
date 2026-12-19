---
name: stage2-quant-ml-prep
description: >-
  Enforces ADR-008 Stage 2 pre-unlock gates and provides anti-leakage implementation
  blueprints for PR-8 (LightGBM/ONNX Meta-Labeler, HMM regime), PR-9/10 (ModelRouter
  fail-open Tier-2 overlay, REPLAY_STRICT), PR-11/12 (PRISM-QD MAP-Elites/CMA-MAE,
  002_stage2_prism_qd.sql), and PR-13 (Tier-B L2 OFI). Use when planning or implementing
  conditional Stage 2 ML, LLM routing, evolutionary search, or L2 microstructure modules.
---

# Stage 2 Conditional Quant / ML / LLM Prep (`ADR-008`)

References: `docs/02-training-algorithm-prism-qd.md`, `docs/03-multi-model-architecture.md`, `docs/09-database-schema-and-adr.md#adr-008`, `storage/postgres/002_stage2_prism_qd.sql`.

## 1. Mandatory Pre-Unlock Gate (Check Before Implementing)
Do **not** activate Stage 2 runtime code or spend cloud LLM budget (`ENABLE_STAGE2_LLM=false` default) unless:
1. At least one Stage 1 deterministic OHLCV baseline passes all 7 statistical validation stages (`CPCV` median Sharpe `>= 1.2` @ `1.5×`, `WFE >= 0.50`, `DSR >= 0.95`, `PBO < 0.20`, `p_SPA < 0.05`).
2. Mode 3 live-tick shadow clears `>= 20` sessions, `>= 50` round-trip trades, `phi_slip <= 1.35×`, `0` risk breaches.
3. Active capital reaches `>= ₹15L–₹25L+` (keeping AI/data burn `<= 0.15%/mo` of active capital).

## 2. Planned Module Blueprints (Anti-Leakage & Determinism)
- **PR-8 — Loop 1 Predictive ML (`app/ml/`)**:
  - `labels.py`: Cost-adjusted Triple-Barrier labels (`>= 3.0×` round-trip cost) + sample uniqueness weighting.
  - `regime.py`: 6-state `RegimeState` (`TREND_LOWVOL`, `TREND_HIGHVOL`, `MEANREV_LOWVOL`, `MEANREV_HIGHVOL`, `CHOP_FLAT`, `SHOCK_EVENT`) + Parkinson vol forecaster (HMM + LightGBM -> ONNX).
  - `meta_labeler.py`: Calibrated LightGBM/ONNX Meta-Labeler outputting `q_t = P(net_win)`. Fit scalers/calibrators strictly inside each Purged/Embargoed CV train fold — zero future leakage.
- **PR-9 & PR-10 — Dual-Protocol `ModelRouter` (`app/llm/`)**:
  - Run Tier-1 batch synthesis weekly (`DailyRegimePlaybook`) and Tier-2 event-driven supervisory overlay asynchronously **off** the sync tick thread, communicating only via atomic Redis keys (`harness:overlay:{symbol}`, `harness:regime:latest`, TTL `max(2.5×interval, 180s)`).
  - **Fail-open guarantee**: expired/unavailable Tier-2 overlays must fall back cleanly to local deterministic L3 risk guards.
  - Enforce hard daily spend caps (`harness:llm:spend:{YYYY-MM-DD}`), point-in-time (`PIT`) guards, and `REPLAY_STRICT` content-addressed cache for deterministic CI replay.
  - Apply `storage/postgres/002_stage2_prism_qd.sql` (`llm_decisions`, `generation_lineage`) only when PR-9 unlocks.
- **PR-11 & PR-12 — PRISM-QD & Arena (`app/evolution/`)**:
  - `pyribs` / `cma` MAP-Elites archive with `CASH_ONLY` sentinel, AST mutators over `StrategyGenome`, and plateau-adjusted GT-Score fitness.
- **PR-13 — Tier-B L2 Micro-Controller (`app/ml/ofi.py`)**:
  - Unlocked ONLY after `>= 6–12` months of licensed 5-level depth data (`v2_ohlcv_l2`) exists.

## 3. Verification Discipline for Stage 2 PRs
- Benchmark every ML/overlay addition as an **incremental out-of-sample lift** vs the unmodified Stage 1 baseline on identical CPCV splits.
- Reject models that degrade calibration (`ECE`), inflate `PBO >= 0.20`, or violate `REPLAY_STRICT` determinism in CI.
