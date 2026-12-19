# 02 — Forecasting, Strategy-Training & Validation Methodology

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [01 — Market Microstructure & SEBI](./01-market-microstructure-kite-sebi.md) · [03 — Multi-Model Architecture (Future)](./03-multi-model-architecture.md) · [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md) · [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md) · [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md) · [09 — Database Schema & ADRs](./09-database-schema-and-adr.md) · [11 — Open-Source NSE Model Research](./11-open-source-nse-model-research.md)
>
> **Scope & Activation Cutline (`ADR-001`)**: **Stage 1 (MVP)** executes **OHLCV-first, zero-LLM deterministic rule baselines** (and optionally a single calibrated LightGBM meta-labeler) over `>= 5` years of licensed intraday OHLCV data ([08](./08-historical-data-licensing-and-tco.md)). **Stage 2 (Conditional Future Expansion)** activates full **PRISM-QD** evolution (`app/evolution/`), L2 `OBI`/`OFI` execution overlays, and `ML-Stage 2` IQL/GRPO **only** after MVP clears positive net OOS expectancy and active capital meets `ADR-008`.

---

## 1. Executive Summary (`ADR-001` & Decision D3)

To train an autonomous NSE trading system that survives real post-April 2026 Zerodha/NSE friction (`~12–18 bps` MIS round-trip, `~28–35 bps` CNC round-trip) and Indian speculative business tax under strict capital preservation (Two-Bucket outer wealth floor + `1×` deployable sleeve, `-1.0%` daily loss kill-switch, `-3%` half-size / `-5%` hard drawdown halt, zero debt), **neither unconstrained RL/MSE price prediction nor blind genetic/LLM search succeeds alone**:

- **Pure Idea A failure mode:** Raw next-price MSE/directional classification optimizes an unaligned objective that ignores asymmetric payoffs, path-dependent stops, and NSE fee hurdles. Unconstrained off-policy RL (`SAC`/`TD3`/`DDPG`) routinely churns `46×–326×` equity/year, depleting capital under Zerodha brokerage + STT.
- **Pure Idea B failure mode:** Blind genetic or LLM-driven search over technical indicators rapidly explodes the effective number of trials ($N_{\text{eff}}$), discovering brittle needle-in-a-haystack optima that collapse out-of-sample, or succumbs to LLM consensus bias and reasoning traps (`arXiv:2609.08719`, `arXiv:2603.27539`).

**Gated Implementation Sequence (`Stage 1 MVP` -> `Stage 2 PRISM-QD`):**

1. **Stage 1 MVP Baseline (OHLCV-First, Zero-LLM):** Fix the Day-1 delta-volume defect, acquire `>= 5` years (`>= 1,250` trading days) of licensed corporate-action-tracked OHLCV bars (`Tier-A` features), benchmark `3–5` simple deterministic rule families (`vwap_reversion`, `orb_breakout`, `ema_pullback`, `vol_compression_break`) across **both `MIS` and `CNC`** in Mode 1 backtests, and optionally train **one** calibrated LightGBM meta-labeler ($q_t = \mathbb{P}(\Pi_{\text{net}} > 0 \mid \mathbf{x}_t, s_t)$) on Cost-Adjusted Triple-Barrier labels.
2. **7-Stage Anti-Overfitting Firewall (All Strategies):** Every MVP or evolved strategy must pass Purged & Embargoed K-Fold, `N=10, k=2` CPCV (`9` OOS paths, median Sharpe `>= 1.2` under `1.5×` stress), Anchored/Rolling WFO (`WFE >= 0.50`) + Untouched Holdout Vault, per-period `DSR >= 0.95` (enforcing `MinTRL`), ensemble CSCV `PBO < 0.20`, Hansen SPA (`p < 0.05`) + Romano-Wolf + Circular-Shift Permutation (`p < 0.05`), and `1,000`-draw Monte Carlo execution/plateau stress before entering Mode 3 live-tick shadow parity validation (`>= 20` NSE sessions, `>= 50` round-trips, slippage ratio `<= 1.35×`, `0` hard risk breaches).
3. **Stage 2 Conditional Expansion (`PRISM-QD` + `Tier-B` L2 + `ML-Stage 2`):** Unlocked only after Stage 1 passes the MVP Go/No-Go gate and capital supports fixed burn (`ADR-008`). Adds `Tier-B` L2 `OBI`/`OFI`/`Micro-Price` execution overlays (once `>= 6–12` months of licensed L2 data exist), MAP-Elites / `CMA-MAE` QD evolution (`<= 10` free numeric genes, AST depth `<= 3`, `CASH_ONLY` sentinel), offline LLM Explorer/Connector mutators, and optional `ML-Stage 2` IQL/GRPO refinement.

> [!NOTE]
> **Locked Stage 2 Local ML Choice (`PR-8`, `₹0/mo` API cost):** Primary meta-labeling uses **`LightGBM` + `Microsoft Qlib DoubleEnsemble` (`MIT`)** exported to `ONNX` (`< 1.5 ms` CPU) directly over [`OHLCVFeatureEngine`](../app/harness/features.py) features. Optional async GPU additions (ablation-gated against `PR-8a` inside the 7-stage firewall) are **`NeoQuasar/Kronos-small` (`MIT`)** bar-close priors and local Indian NLP Layer-3 filing vetoes (`AI4Invest-Indian-FinBERT` for personal R&D only due to `CC-BY-NC-SA-4.0`; `ModernBERT`/`DeBERTa-v3` fine-tune for commercial-clean use). Direct deployment of community pre-trained HF NSE directional checkpoints is rejected (see [11 — Open-Source NSE Model Research](./11-open-source-nse-model-research.md)).

> [!IMPORTANT]
> **Mandatory Codebase Prerequisite Before Any Model Training:** [`CandleAggregator.apply_tick`](../app/candle_engine.py#L45-L75) currently executes `candle.volume += tick.volume` (line `72`), while [`KiteMarketDataAdapter.normalize_tick`](../app/adapters.py#L103-L130) maps Kite's **cumulative daily** `total_volume_traded` into `Tick.volume` (line `122`). Summing cumulative daily volume on every ~1 Hz tick inflates `1m`/`5m`/`15m` volumes by **~60×–10,000×**, corrupting VWAP, volume z-score, and bar participation features. Per-tick delta volume ($\max(0, V_t - V_{t-1})$) MUST be fixed in Phase 1 PR-1 before generating training datasets (see [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md)).

---

## 2. Next-State Prediction + Reward (Idea A): Targets, Features & RL Comparison

### 2.1 Why Naive Next-Price Prediction & High-Frequency Churn Lose on NSE

1. **Payoff Asymmetry vs. Hit Rate:**
   Expected net PnL per round-trip trade is:
   $$\mathbb{E}[\Delta \Pi_{\text{net}}] = p\,\bar{W} - (1-p)\,\bar{L} - c_{\text{RT}}$$
   A classifier boasting `60%` directional accuracy loses money whenever adverse tail moves exceed clipped gains. For example, with $p = 0.60$, $\bar{W} = 10\text{ bps}$, $\bar{L} = 18\text{ bps}$, and $c_{\text{RT}} = 15\text{ bps}$, $\mathbb{E}[\Delta \Pi_{\text{net}}] = 0.60(10) - 0.40(18) - 15 = -16.2\text{ bps/trade}$. Standard MSE and cross-entropy next-bar objectives ignore path dependency, spread crossing, and left-tail skewness.
2. **Post-April 1, 2026 Zerodha / NSE Transaction Cost Hurdle (`01` Sec 5 SSOT):**
   - **Equity `MIS` (Live MVP Sleeve):** `~12–18 bps` all-in at `₹1,00,000` (`8.27 bps` explicit + `4–10 bps` spread/slippage); `~15–21 bps` at `₹25,000` (`10.63 bps` exact / `10.53 bps` contract-note STT rounded); `3.55 bps` asymptotic statutory floor.
   - **Equity `CNC` (Offline Swing Benchmark; Gated Live):** `~28–34 bps` all-in at `₹1,00,000` (`23.78 bps` explicit incl. `₹15.34` DP); `~32–38 bps` at `₹25,000`.
   - **HFT Impossibility:** Retail Kite `10 OPS / 400 OPM / 5,000 orders/day` limits plus sub-minute volatility scaling ($\sigma_{1\text{s}} \approx 0.6\text{–}1.3\text{ bps}$ vs `~12–18 bps` hurdle) prevent sub-minute churning. **Decision D1** targets **5–15 selective `MIS` trades/day** on **`5m–30m` horizons** gated by **`>= 3.0×` RT cost edge** (`>= 36–54 bps` expected move at `₹1L`).
3. **Non-Stationarity & NSE Intraday Seasonality:**
   NSE equities exhibit U-shaped intraday volatility (`09:15–09:45 IST` open imbalance, `11:30–13:30 IST` midday chop, `14:30–15:15 IST` MIS square-off flow, `15:30–15:40 IST` CAS on F&O stocks) and GARCH volatility clustering.

### 2.2 Tier-A (MVP OHLCV) vs. Tier-B (Future L2) Predictive Targets

To eliminate train/serve skew (`ADR-001` / `ADR-003`), Loop 1 strictly separates **Tier-A bar-native targets** (100% reproducible on 5+ years of licensed OHLCV bars) from **Tier-B L2 microstructure targets** (deferred until `>= 6–12` months of licensed L2 depth exist):

| Tier | # | Predictive Target | Exact Mathematical Formulation | Role in `Trading-bot` |
|---|---|---|---|---|
| **Tier-A (MVP)** | **1** | **Cost-Adjusted Triple-Barrier Labels** *(López de Prado, 2018)* | Dynamic 5m volatility $\sigma_t$ (Garman-Klass / Parkinson EWMA). Upper profit barrier $u_t = \max(k_{\text{pt}}\sigma_t,\; \kappa_{\min} c_{\text{RT}})$ with $\kappa_{\min} \ge 3.0$, lower stop barrier $d_t = k_{\text{sl}}\sigma_t$, vertical expiry $t + H$. Label $y_t \in \{+1, -1, 0\}$ by first barrier touched; weight rows by **sample uniqueness** $w_i$ (average $1/\text{concurrency}_t$). | Path-dependent labeling ensuring `+1` labels clear full 2026 Zerodha RT friction by $\ge 3.0\times$. |
| **Tier-A (MVP)** | **2** | **Calibrated Meta-Labeling** *(López de Prado, 2018)* | Primary `StrategyGenome` emits candidate side $s_t \in \{0, +1\}$ (long-only per D1). Secondary isotonic/Platt-calibrated LightGBM/ONNX classifier predicts $q_t = \mathbb{P}(\Pi_{\text{net}} > 0 \mid \mathbf{x}_t, s_t)$. Forces **`CASH` ($m_t = 0$)** whenever $q_t < q^*$ or $\hat{\mathbb{E}}[\Delta\Pi_{\text{net}}] < 3.0\,c_{\text{RT}}$. | Decouples *directional hypothesis* from *precision & bet sizing*; optional single ML filter in MVP after baseline rules are benchmarked. |
| **Tier-A (MVP)** | **3** | **6-State Regime & Parkinson Vol Forecaster** | Gaussian/Student-$t$ HMM + Bayesian Online Changepoint + LightGBM forecasting next-30m Parkinson volatility $\hat{\sigma}_{30\text{m}}$ and posterior vector $\mathbf{p}_{\text{reg},t} \in \Delta^5$ over `{TREND_LOWVOL, TREND_HIGHVOL, MEANREV_LOWVOL, MEANREV_HIGHVOL, CHOP_FLAT, SHOCK_EVENT}`. | Volatility & regime persistence ($R^2 \approx 0.3\text{–}0.6$) drives deterministic rule routing and risk scaling (`SHOCK_EVENT` unifies open-gap & intraday shock regimes). |
| **Tier-A (MVP)** | **4** | **Heteroscedastic Net Return & Uncertainty** | Quantile GBDT outputting $(\hat{\mu}_t, \hat{\sigma}_t)$ over horizon $H \in [5\text{m}, 30\text{m}]$. Trade allowed only if $\hat{\mu}_t - z_\alpha\hat{\sigma}_t > 3.0\,c_{\text{RT}}$. | Enforces uncertainty-aware capital preservation during spread/volatility expansion. |
| **Tier-B (Future)** | **5** | **L2 OBI, Micro-Price & OFI** *(Cont, Kukanov & Stoikov, 2014; Stoikov, 2018)* | Computed from 5-level `MODE_FULL` `Tick.depth`:<br>$\text{OBI}_t^{(L)} = \dfrac{\sum_{\ell=1}^L w_\ell(V_\ell^b - V_\ell^a)}{\sum_{\ell=1}^L w_\ell(V_\ell^b + V_\ell^a)}$, $P_{\text{micro},t} = \dfrac{V_1^b P_1^a + V_1^a P_1^b}{V_1^b + V_1^a}$, $\text{OFI}_t = \sum_{n \in \Delta t} (\Delta W_n^b - \Delta W_n^a)$. | **Deferred from MVP alpha models** because historical OHLCV has zero L2 depth (`04` §5.5). Activated later strictly as an isolated **Execution Micro-Controller** (passive limit placement / spread veto) once licensed L2 history exists. |

Where $\Delta W_n^b$ and $\Delta W_n^a$ in Tier-B OFI track changes in best bid/ask depth queues across consecutive ticks:
$$\Delta W_n^b = \mathbb{I}(P_n^b \ge P_{n-1}^b) V_n^b - \mathbb{I}(P_n^b \le P_{n-1}^b) V_{n-1}^b, \qquad \Delta W_n^a = \mathbb{I}(P_n^a \le P_{n-1}^a) V_n^a - \mathbb{I}(P_n^a \ge P_{n-1}^a) V_{n-1}^a$$

### 2.3 Reinforcement Learning Algorithms Comparison (2024–2026 State of the Art)

Recent reproducibility audits (`RL-pricing` Nov 2026; `MetaTrader`, `arXiv:2505.12759`) show naive end-to-end RL trained on raw prices frequently underperforms `1/N` or destroys capital via turnover churning (`46×–326×` equity/yr for unconstrained `SAC`/`TD3`/`DDPG`). RL is excluded from MVP (`Stage 1`) and reserved strictly for **`ML-Stage 2`** structured exit/sizing refinement:

| Algorithm | Key Literature | Mechanism | Strengths for NSE Trading | Failure Modes & Risks | Role in Roadmap |
|---|---|---|---|---|---|
| **PPO** | Schulman et al. (2017); `arXiv:2601.22113` (Jan 2026) | On-policy clipped surrogate objective + GAE value critic | Stable policy updates; `arXiv:2601.22113` showed PPO-CNN reduced arrival slippage `59%` vs VWAP | High sample complexity; prone to single-path overfitting unless domain-randomized over CPCV blocks | Secondary `ML-Stage 2` option for execution slicing |
| **SAC** | Haarnoja et al. (2018) | Off-policy maximum-entropy actor-critic | Smooth continuous allocation; sample-efficient replay buffer | Severe turnover churning (`46×–326×`/yr) & Q-value overestimation across regime shifts | **Rejected** for entry discovery |
| **Offline RL (CQL / IQL)** | Kumar et al. (2020); Kostrikov et al. (2022); `arXiv:2505.12759` | Learns strictly from logged trajectories; CQL penalizes OOD Q-values; IQL uses expectile regression without querying OOD actions | Zero unsafe live exploration; trains on logged shadow fills & risk-governed stops | Over-conservatism or distribution-shift collapse when live regime leaves offline support (`arXiv:2505.12759`) | **`ML-Stage 2` Primary RL:** exit / trailing-stop refinement after `>= 50,000` shadow trades |
| **Decision Transformer (DT)** | Chen et al. (2021); `LoRA-DT` (`arXiv:2411.17900`); `arXiv:2511.16475` | Autoregressive sequence modeling conditioned on Return-to-Go (RTG) | Supervised cross-entropy stability (no Bellman divergence) | Cannot stitch suboptimal trajectories well; high RTG prompts trigger OOD hallucination | Experimental offline baseline only |
| **GRPO / GSPO** | Shao et al. (2024); `Trading-R1` (`arXiv:2509.11420`); `Alpha-R1` (`arXiv:2512.23515`); `Trade-R1` (`arXiv:2601.03948`); `arXiv:2605.25527` | Critic-free group-relative advantage $\hat{A}_i = \frac{r_i - \text{mean}(\mathbf{r})}{\text{std}(\mathbf{r})}$; GSPO uses sequence-level importance ratios | Eliminates noisy value-critic in low-SNR finance; `arXiv:2605.25527` beat PPO & Q-learning on OFI PnL/drawdown; `Alpha-R1` hit OOS Sharpe `1.62` (S&P 500) / `2.23` (CSI 300) | Pure outcome-only GRPO induces **reward hacking** (`>22%` hallucination in `Trade-R1` without process verification); requires GPU fine-tuning | **`ML-Stage 2+` SLM RL:** fine-tuning open-weight `8B` event veto (`>= ₹50L+` AUM) |

### 2.4 Exact Reward Function Formulations

1. **Differential Sharpe Ratio (`DSR-RL`)** *(Moody & Saffell, 1998, 2001)* — step-wise online gradient of Sharpe with EMA decay $\eta \in (0.005, 0.05)$:
   $$A_t = A_{t-1} + \eta(R_t - A_{t-1}), \qquad B_t = B_{t-1} + \eta(R_t^2 - B_{t-1}), \qquad D_t = \frac{B_{t-1}\Delta A_t - \frac{1}{2}A_{t-1}\Delta B_t}{\left(B_{t-1} - A_{t-1}^2 + \epsilon\right)^{3/2}}$$
   *Caveat:* Penalizes upside breakout variance symmetrically with downside losses and becomes numerically noisy when $B_{t-1} \approx A_{t-1}^2$.
2. **Differential Downside Deviation / Sortino Ratio** *(Moody & Saffell, 2001)* — penalizes *only* negative returns ($DD_t^2 = DD_{t-1}^2 + \eta(\min(R_t, 0)^2 - DD_{t-1}^2)$):
   $$D_t^{\text{Sortino}} = \begin{cases} \dfrac{R_t - \frac{1}{2}A_{t-1}}{DD_{t-1} + \epsilon} & \text{if } R_t > 0 \\[8pt] \dfrac{DD_{t-1}^2\left(R_t - \frac{1}{2}A_{t-1}\right) - \frac{1}{2}A_{t-1} R_t^2}{\left(DD_{t-1}^2 + \epsilon\right)^{3/2}} & \text{if } R_t \le 0 \end{cases}$$
3. **Asymmetric Drawdown-Penalized Fee-Adjusted PnL (Primary Capital-Preservation Objective):**
   Let $R_t^{\text{net}} = q_{t-1} r_t - c_{\text{RT}}(|\Delta q_t|, \text{spread}_t, \text{fees})$ and running drawdown $DD_t = 1 - E_t / \max_{s \le t} E_s$:
   $$r_t^{\text{cap}} = R_t^{\text{net}} - \lambda_{\text{loss}}\max(0, -R_t^{\text{net}})^\beta - \lambda_{\text{dd}}\max(0, DD_t - DD_{\text{soft}})^2 - \lambda_{\text{var}}\hat{\sigma}_t^2 q_t^2 - \lambda_{\text{turn}}|\Delta q_t| c_{\text{RT}}$$
   Canonical defaults: $\lambda_{\text{loss}} = 2.0 \in [1.5, 2.5]$, $\beta = 1.25 \in [1.0, 1.5]$, $\lambda_{\text{dd}} = 5.0$, $DD_{\text{soft}} = 0.02$ (`2%` soft onset ahead of `-3%` half-size / `-5%` hard halt), $\lambda_{\text{var}} = 0.5$, $\lambda_{\text{turn}} = 1.0$, and terminal shaping $\gamma_{\text{cal}} \cdot \frac{\text{CAGR}}{\max(\text{MDD}, 0.02)}$ with $\gamma_{\text{cal}} = 0.25$.
4. **Dynamic-Effect Semantic Reward (`Trade-R1`, `arXiv:2601.03948`, Jan 2026)** *(for `ML-Stage 2+` SLM GRPO)*:
   Given realized cost-adjusted return $r$ and triangular RAG verification consistency score $s \in [0, 1]$ (Factuality $\times$ Deduction $\times$ Evidence-Decision consistency):
   $$\mathcal{G}(r, s) = \begin{cases} r \cdot (0.5 + s) & \text{if } r > 0 \\ r \cdot (2 - s) & \text{if } r \le 0 \end{cases}$$

---

## 3. Natural Selection & Evolutionary Search (Idea B — Conditional Stage 2)

> **Library Reuse Guidance (`ADR-008`):** When Stage 2 activates QD search, reuse **`pyribs`** (CMA-MAE / MAP-Elites archives), **`cma`** (CMA-ES), and **`arch.bootstrap`** (`StationaryBootstrap`, `SPA`) rather than reimplementing mathematical routines from scratch.

### 3.1 Comparative Analysis of Evolutionary & Agentic Paradigms (2024–2026)

| Paradigm | Key Literature | Mechanism | Strengths for NSE Trading | Weaknesses / Overfitting Risks |
|---|---|---|---|---|
| **CMA-ES** | Hansen & Ostermeier (2001); `CMA-MAPPO` (`arXiv:2612.14101`) | Adapts mean $\mathbf{m}$, step-size $\sigma$, and covariance $\mathbf{C}$ over $\theta \in \mathbb{R}^d$ | Derivative-free optimizer for $d \le 50$ continuous risk/threshold genes; scale/rotation invariant | Collapses to a single optimum (destroys regime diversity); cannot edit discrete AST/DSL structure |
| **Genetic Algorithms / NSGA-II** | Deb et al. (2002) | Population crossover/mutation + non-dominated Pareto sorting + crowding distance | Optimizes conflicting objectives (Sharpe vs MDD vs Turnover); handles mixed discrete/continuous genes | Premature convergence & parameter bloat without strict parsimony |
| **MAP-Elites / CMA-MAE / `GoAnt`** | Mouret & Clune (2015); Fontaine & Nikolaidis (`CMA-MAE`, `arXiv:2205.10752`); `arXiv:2601.22113`; **`GoAnt`** (`arXiv:2609.08719`, Sep 2026) | Quality-Diversity (QD) archive retaining best elites per behavioral cell. `CMA-MAE` anneals cell thresholds; **`GoAnt`** uses **label-free descriptors** + isolated Explorer/Exploiter/Connector islands + Queen budget dispatcher | Preserves specialist strategies across trend, mean-reversion, chop, and `SHOCK_EVENT` niches; `GoAnt` beat alpha baselines by `57%–97%` and retained `64%–67%` IS quality OOS (`2023–2026` data) | Requires strictly **label-free** cell axes (zero future-return leakage) and accurate online regime routing |
| **PBT / PB2** | Jaderberg et al. (2017); Parker-Holder et al. (2020) | Asynchronous worker copying & hyperparameter perturbation across rolling windows | Adapts neural RL learning rate & entropy dynamically | Weight copying across regimes causes **catastrophic forgetting** (`ACL 2026 Short #18`) |
| **LLM-Guided Code / Config Evolution** | DeepMind **`AlphaEvolve`** (`arXiv:2506.13131`); Microsoft **`RD-Agent(Q)`** (`arXiv:2505.15155`, NeurIPS 2025); **`QuantaAlpha`** (`arXiv:2602.07085`, 2026); **`EvoPrompt`** (ICLR 2024) | Frontier LLM proposes semantic hypotheses and mutates/crosses over DSL expressions or configs inside a QD program DB | Explores *structural* space unreachable by numeric optimizers; `RD-Agent(Q)` achieved `~2×` ARR with `70%` fewer factors | **Execution Trap & Reasoning Trap** (`arXiv:2609.08719`): consensus homogenization & pre-training leakage unless gated by post-cutoff forward proof |
| **Multi-Agent Debate / Memory (MAS)** | **`FinMem`** (`arXiv:2311.13743`); **`FinCon`** (`arXiv:2407.06567`); **`TradingAgents`** (`arXiv:2412.20138`) | Layered memory decay, verbal manager-analyst reinforcement, Bull/Bear debate | Useful for qualitative offline post-mortem critique & macro/news veto rubrics | **Reproducibility Failure (`arXiv:2603.27539`, Mar 2026):** Auditing `12` MAS frameworks showed **none passed `>2/5` evaluation criteria**, and `FinMem`'s `+23.26%` MSFT return **flipped to `-22.04%`** under slight window + cost shifts. Never place live MAS debates in intraday loops. |

### 3.2 Canonical `StrategyGenome` Specification (SSOT Link)

The canonical Pydantic `StrategyGenome` contract (`<= 10` free numeric genes, bounded `CompiledSignalAST` grammar with `AST depth <= 3`, `NicheTarget`, `ExecutionParams`, `RegimeFilter`, `SoftRiskParams`, `threshold_profile_id`, `regime_veto_rubric`, and `"cash_only"` sentinel) is defined **once** as the Single Source of Truth in **[04 — Trading Harness & Simulator (§3.2)](./04-trading-harness-simulator.md#32-shared-feature-canonical-strategygenome-dsl-order--ledger-contracts)**, matching the `genomes` Postgres table in [09 — Database Schema & ADRs](./09-database-schema-and-adr.md).

### 3.3 Multi-Objective Fitness Function & Hard Disqualification Gates

PRISM-QD never optimizes raw PnL or raw unadjusted Sharpe. Every candidate genome passes through **Hard Disqualification Gates (Fitness = $-\infty$)** followed by **Multi-Objective MAP-Elites (MOME)** Pareto + Plateau-Adjusted scalarized ranking within each cell:

1. **Hard Disqualification Gates ($\text{Fitness} = -\infty$):**
   - Any zero-debt, negative-cash, short-sale, leverage `> 1.0×`, or unsquared `MIS` position past `15:15 IST` violation.
   - Trade count $N_{\text{trades}} < N_{\min}$ across validation folds ($N_{\min} = 60$ for intraday `MIS`; $N_{\min} = 30$ for `CNC` swing—eliminates low-sample outliers).
   - Worst fold / path max drawdown $\text{MDD} > \text{MDD}_{\text{cap}}$ (strictly capped by `5.0%` account hard limit).
   - Profit-to-Fee Ratio $\frac{\text{Gross Profit}}{\text{Total Fees + Slippage}} < 1.8$ (eliminates fee churners).
   - Daily trade cadence exceeding the D5/D1 cap (`<= 20` default / `25` hard max trades/day) or client throttle (`> 5 OPS`).

2. **Multi-Objective Pareto Vector $\mathbf{F}(g)$ & Plateau-Adjusted Scalar Niche Score $S(g)$:**
   $$\mathbf{F}(g) = \Big(\; \widetilde{SR}_{\text{net}}^{\text{CPCV}},\;\; \text{Sortino}_{\text{net}},\;\; -\text{MDD}_{\text{worst}},\;\; \text{FeeEff},\;\; \text{Plateau}(g) \;\Big)$$
   where **Parameter-Neighborhood Stability** measures resistance to parameter jitter across $\pm 10\%$ perturbations $\mathcal{N}_{0.10}(g)$:
   $$\text{Plateau}(g) = \frac{\min_{\delta \in \mathcal{N}_{0.10}(g)} SR_{\text{net}}(g + \delta)}{\max\!\big(SR_{\text{net}}(g),\; \epsilon\big)} \in [0, 1]$$
   Within each cell, candidates along the Pareto frontier are ranked by the **Deflated Plateau-Adjusted GT-Score** (`arXiv:2609.08719`):
   $$S(g) = \text{median}_{\text{CPCV}}\!\left(\text{Sortino}_{\text{net}}\right) \cdot \sqrt{\text{Plateau}(g)} - \lambda_1\,\text{MDD}_{95} - \lambda_2\,\frac{\text{Complexity}(g)}{C_{\max}} - \lambda_3\,\max\!\Big(0,\; \rho_{\max}(g, \mathcal{A}) - 0.65\Big)$$
   with canonical defaults $\lambda_1 = 2.0$, $\lambda_2 = 0.15$, $\lambda_3 = 0.50$, $C_{\max} = 10$, $\text{Complexity}(g) = \text{active\_numeric\_genes} + \text{ast\_depth}$, and $\rho_{\max}(g, \mathcal{A})$ penalizing return correlation `> 0.65` with existing archive elites.

### 3.4 Six Structural Defenses Against Evolutionary Overfitting

1. **Cumulative Postgres Trial Ledger (Zero Hidden Trials):** Every mutated, crossed-over, or CMA-refined genome—including discarded failures—is logged in Postgres (`genomes` and `generation_lineage` in [09](./09-database-schema-and-adr.md)) **before** evaluation. Effective independent trials $N_{\text{eff}}$ are computed across the *entire* cumulative ledger via Optimal Number of Clusters (ONC) correlation clustering (López de Prado & Lewis, 2019).
2. **Label-Free QD Descriptors (`GoAnt`, `arXiv:2609.08719`):** Archive coordinates use strictly ex-ante or label-free structural/behavioral properties (target regime mask, horizon class, realized turnover bin, AST complexity, signal autocorrelation)—never future return quantiles.
3. **Multi-Fold + Perturbed Fitness Evaluation:** Fitness inside evolution is scored on the **lower quartile** across purged time blocks evaluated under both `1.0×` and `1.5×` slippage + adverse execution stress—never the best fold or mean.
4. **Strict Parsimony & Search-Budget Caps:** Hard cap of `<= 10` free numeric genes and AST depth `<= 3`; bounded search budget (`15–25` generations × `40–60` population) per rolling window before rotating out-of-sample blocks.
5. **Non-Communicating Island Isolation:** Separating **Explorer** (frontier LLM novel AST hypotheses), **Connector** (frontier LLM cross-niche crossover), and **Exploiter** (`CMA-MAE` continuous refinement) prevents frontier LLM consensus bias from collapsing population diversity.
6. **Three-Tier Data Firewall & Vault Governance:** `Development / Evolution Split` -> `Purged CPCV & SPA Gate` -> `Untouched Holdout Vault (cryptographically path-locked, opened strictly once per quarterly release cohort; rolls forward only after new live data accrues)` -> `Live-Tick Shadow Parity Gate`.

---

## 4. PRISM-QD Hybrid Architecture: 4-Loop Specification *(Stage 2)*

```mermaid
flowchart TB
    subgraph L1["Loop 1: Offline Predictive World Model (Weekly / Monthly)"]
        direction LR
        D1["5+ Yr Licensed OHLCV + Corporate Actions\n(Tier-B L2 Tick.depth when >=6-12m collected)"] --> F1["Point-in-Time Stationary Features"]
        F1 --> M1["6-State HMM + LGBM Parkinson Vol"]
        F1 --> M2["Tier-B OFI / Micro-Price Overlay (Future)"]
        F1 --> M3["Cost-Adjusted Triple-Barrier + Calibrated ONNX Meta-Labeler"]
    end

    subgraph L2["Loop 2: Offline Walk-Forward QD Evolution (Weekly / CUSUM-Triggered Batch)"]
        direction LR
        ARC["MAP-Elites / CMA-MAE Archive\n(24-36 Cells + CASH_ONLY Sentinel)"]
        LLM["Tier-1 Frontier LLM Workers\nExplorer (30%) + Connector (20%)"]
        CMA["CMA-MAE Exploiter (50%)\nBounded Continuous Genes"]
        SIM["Deterministic NSE Simulator\n(Apr-2026 Fees + Bar/L2 Fill + Latency)"]
        VAL["7-Stage Statistical Firewall\n(CPCV + DSR>=0.95 + PBO<0.20 + SPA + MC)"]
        LED[("Postgres Trial Ledger\n(N_total -> ONC N_eff)")]

        ARC --> LLM
        ARC --> CMA
        LLM --> SIM
        CMA --> SIM
        SIM --> LED
        SIM --> VAL
        VAL -- "Pass" --> ARC
    end

    subgraph L3["Loop 3: Live-Tick Shadow Paper Validation (09:15-15:30 IST)"]
        direction LR
        WS["Live Kite MODE_FULL WS (Ephemeral Buffer)\n-> MarketDataService.ingest_tick"] --> FE["Shared FeatureEngine + Frozen ONNX"]
        FE --> SH["K=5-15 MVP / up to 24 Shadow Elites + CASH_ONLY\n(Isolated SimulatedBroker & Ledgers)"]
        T2["Tier-2 Event-Driven Veto\n(Jev 1.16 / Gemini Decision 2 -> Fail-Open TTL)"] -. "RegimeOverlay" .-> SH
        SH --> FID["Execution Parity & Drift Monitor\n(Slippage Ratio phi_slip + ECE/Brier)"]
    end

    subgraph L4["Loop 4: Capital-Preserving Live Execution & Fast Demotion"]
        direction LR
        GATE["4-Lock Promotion Proof Gate\n(>=20 Sessions, >=50 Trades, 2+ Regimes)"] --> CAN["Canary Ramp: 10% -> 25% -> 50% -> 100%"]
        CAN --> GOV["Non-Bypassable 10-Layer RiskGovernor\n(Two-Bucket, -1% Daily, -3%/-5% DD, +0.5R BE, 15:15 Flatten)"]
        GOV --> KITE["KiteLiveBroker (<=5 OPS, market_protection)"]
        KITE --> DEM["Fast Demotion Watch\n(CUSUM + Slippage >1.75x + DD >=3%)"]
    end

    M1 -- "Frozen ONNX (<1-3 ms)" --> SIM
    M3 -- "Frozen ONNX (<1-3 ms)" --> SIM
    M1 -- "Frozen ONNX (<1-3 ms)" --> FE
    M2 -. "Optional Tier-B Overlay" .-> FE
    M3 -- "Frozen ONNX (<1-3 ms)" --> FE
    ARC -- "Top Validated Elites" --> SH
    FID -- ">=20d Shadow Parity Proof" --> GATE
    DEM -- "Auto-Demote to Shadow/CASH\n+ Post-Mortem Trace" --> LLM
```

### 4.1 Loop Mechanics & Operational Cadence

1. **Loop 1 — Offline Predictive World-Model Training (Monthly / Quarterly):**
   - Builds strictly point-in-time stationary **Tier-A OHLCV features** from `>= 5` years (`>= 1,250` trading days) of corporate-action-adjusted Postgres `candles_1m`/`5m`/`15m` (plus optional Tier-B `Tick.depth` execution overlays once multi-month licensed L2 data exists).
   - Fits the **6-state HMM + LightGBM Parkinson volatility forecaster** and **Cost-Adjusted Triple-Barrier + Calibrated Meta-Labeler** (`ONNX`, `<1–3 ms` inference) via Purged & Embargoed K-Fold CV + Isotonic/Platt calibration.
2. **Loop 2 — Offline Walk-Forward QD Evolution (`ADR-008` Weekly / CUSUM-Triggered Batch):**
   - Maintains a `24–36` cell MAP-Elites / CMA-MAE archive: `6 Regimes × 2 Horizons (MIS Intraday / CNC Swing) × 2–3 Turnover/Risk Profiles` (label-free coordinates) with a permanent **`CASH_ONLY` sentinel** per cell.
   - Weekly/triggered evaluation budget (`100–200` candidates): `30%` Frontier-LLM **Explorer**, `20%` Frontier-LLM **Connector** (using Batch API `50%` discount), and `50%` **CMA-MAE Exploiter**.
   - Every candidate is evaluated in the deterministic NSE simulator, logged to the cumulative Postgres trial ledger, and gated by the **7-Stage Validation Firewall** (Section 5).
3. **Loop 3 — Live-Tick Shadow Paper Validation (Continuous Intraday `09:15–15:30 IST`):**
   - Live Kite `MODE_FULL` ticks flow once through [`MarketDataService.ingest_tick`](../app/service.py#L22-L25) -> shared `FeatureEngine` -> frozen Loop-1 ONNX models, fanning out immutable snapshots to `5–15` (MVP) or up to `24` (Stage 2) validated shadow candidates + `CASH_ONLY` in isolated ledgers. Raw Kite ticks stay in ephemeral session memory and purge at EOD per `ADR-003`.
   - Tracks real-time **Execution Fidelity Ratio** $\phi_{\text{slip}} = \frac{\text{Shadow Realized Slippage}}{\text{Backtest Modeled Slippage}}$ and **Meta-Labeler Calibration Error (ECE / Brier score)**.
4. **Loop 4 — Capital-Preserving Live Allocation, Promotion & Fast Demotion:**
   - **Promotion Proof Gate (Execution Parity & Non-Inferiority):** Candidate must satisfy ALL checks: (a) passed 7-stage offline validation (`CPCV median Sharpe >= 1.2` under `1.5×` cost stress, `0` losing paths), (b) **`>= 20` live NSE shadow sessions** (`>= 15` minimum `MIS` / `>= 20` `CNC` floor, canonical `>= 20` sessions across `>= 2` volatility regimes) AND **`>= 50` completed shadow round-trips**, (c) net realized shadow PnL `> 0` after full Dec-2026 NSE costs, (d) shadow MDD `<= 2.5%` (`<= 50%` of live halt limit), (e) **$\phi_{\text{slip}} \le 1.35\times$** and non-inferiority `t-stat` parity against backtest trade distribution *(note: a 20-day shadow sample has annualized Sharpe SE $\approx 3.6$, so shadow checks verify operational execution parity rather than falsely claiming `p < 0.05` alpha significance)*, (f) `0` hard `RiskGovernor` breaches, and (g) 4-lock unlock (`LIVE_TRADING_ENABLED=true`, `LIVE_CAPITAL_CAP_INR`, Redis `LIVE_UNLOCK_TOKEN`, `mode="LIVE"`).
   - **Canary Capital Ramp & Sleeve Allocation:** Stage 1 starts at **`10%`** of cap (`1` concurrent position, `₹25,000–₹50,000` max single-position notional, `₹500/day` hard daily INR loss limit) -> **`25%`** -> **`50%`** -> **`100%`**, requiring **`>= 5` profitable sessions AND `>= 20` profitable live trades** per stage. Multi-elite Mode 4 allocation (`Stage 2`) is armed by `genome_ids` cohort / portfolio config within the shared `LIVE_CAPITAL_CAP_INR` budget.
   - **Deterministic Fast Demotion:** Immediate auto-demotion to Shadow / `CASH` if:
     1. **One-Sided CUSUM / Page-Hinkley** detects negative drift in net per-trade expectancy: $g_t = \max(0, g_{t-1} + (\mu_0 - R_t^{\text{net}} - \delta)) > h_{\text{alarm}}$.
     2. Live drawdown hits `-3.0%` (`0.5×` size degrade + Canary demote) or `-5.0%` (`HARD_HALT` + flatten + demote).
     3. Realized live slippage exceeds **`> 1.75×`** modeled/shadow budget over any rolling window of `10` consecutive trades, post-grace broker reconciliation diverges (`qty != 0` or unexplained cash drift), or feed status leaves `FRESH`.

### 4.2 End-to-End PRISM-QD Pseudocode *(Stage 2 Orchestration)*

```python
# Target orchestration blueprint (Stage 2): app/evolution/prism_qd.py

def loop1_train_world_models(candles_df, cost_model) -> WorldModels:
    features = build_pit_stationary_features(candles_df, price_basis="ADJUSTED", volume_mode="delta")
    regime_vol_model = train_hmm_lgbm_purged(features, n_states=6, target="parkinson_vol_30m")

    # Cost-adjusted Triple-Barrier labels >= 3.0x Zerodha RT cost + uniqueness weights
    tb_labels, sample_weights = triple_barrier_labels(
        prices=candles_df.close, vol=regime_vol_model.pred_vol,
        min_tp_bps=3.0 * cost_model.roundtrip_bps(product="MIS"), max_hold_bars=12,
    )
    meta_labeler = train_calibrated_lgbm_purged_cv(
        features, tb_labels, sample_weight=sample_weights, calibration="isotonic", n_splits=5, embargo_pct=0.02
    )
    return export_frozen_onnx(regime_vol_model, meta_labeler)


def loop2_weekly_qd_evolution(archive: MapElitesArchive, world_models: WorldModels, ledger: TrialLedger):
    post_mortems = ledger.fetch_recent_shadow_failures(limit=25)
    candidates: list[StrategyGenome] = []
    candidates += llm_explorer.propose(archive.empty_or_weak_cells(), post_mortems, n=45, max_genes=10, max_ast_depth=3)
    candidates += llm_connector.crossover(archive.uncorrelated_elites(), n=30)
    candidates += cma_mae_exploiter.sample(archive.cells(), n=75)

    for genome in candidates:
        ledger.record_trial_start(genome)  # Logged BEFORE evaluation (zero hidden trials)
        if not passes_hard_disqualification(genome):
            ledger.record_result(genome, fitness=-math.inf, reason="HARD_GATE")
            continue

        report = run_7_stage_validation(
            genome=genome, world_models=world_models, sim=NSEEventDrivenSim,
            n_eff=ledger.estimate_effective_trials_onc(),
        )
        ledger.record_result(genome, report=report)
        if report.passed_all_7_stages:
            archive.try_insert_pareto(cell=genome.niche_target, genome=genome, score=report.gt_score)

    return archive.select_shadow_cohort(k=24, include_cash_sentinel=True)


def loop3_4_live_tick_step(event, state_mgr, feature_eng, world_models, shadow_bots, live_runner, overlay, session, cost_model):
    features = feature_eng.update(event)                          # Shared ONCE across all bots (<1ms)
    market_state = state_mgr.get_state(event.symbol)
    regime_probs, pred_vol = world_models.infer_fast(features)    # Frozen ONNX (<1-3ms)

    for bot in shadow_bots:
        intents = bot.policy.on_event(event, features, bot.portfolio.view(), overlay)
        bot.step_risk_and_sim_broker(event, intents, features, market_state, session, overlay)

    if live_runner.is_armed():
        active_weights = allocate_regime_weights(live_runner.promoted_elites, regime_probs, live_runner.ledger)
        for bot, weight in active_weights.items():
            intents = bot.policy.on_event(event, features, live_runner.ledger.view(), overlay)
            for intent in intents:
                q_t = world_models.meta_labeler.predict_proba(features, intent)
                if q_t < bot.genome.meta_prob_min:
                    continue  # Default to CASH
                cost_est = cost_model.estimate_roundtrip(intent.symbol, intent.product, intent.qty, intent.limit_price)
                decision = live_runner.risk_governor.evaluate(
                    intent=intent, market=market_state, features=features,
                    session=session, regime=overlay, portfolio=live_runner.ledger.view(),
                    cost_est=cost_est, genome_limits=bot.genome.risk_overrides, q_t=q_t,
                )
                if decision.status in {"APPROVED", "CLIPPED"} and decision.approved_order is not None:
                    live_runner.kite_broker.submit(decision.approved_order)
        live_runner.check_cusum_and_demote(alarm_h=4.0, max_slip_ratio=1.75)
```

---

## 5. Seven-Stage Anti-Overfitting & Statistical Validation Protocol

Every strategy (MVP rule baseline or Stage-2 evolved `StrategyGenome`) MUST sequentially clear **all 7 stages** below over **`>= 5` years (`>= 1,250` trading days)** of corporate-action-tracked, survivorship-free OHLCV data before admission to Mode 3 live-tick shadow validation. **Failing any single gate equals immediate hard rejection.**

| Stage | Method | Exact Criterion / Threshold | Primary Overfitting Failure Caught |
|---|---|---|---|
| **1** | **Purged & Embargoed K-Fold CV** | Purge `[t_i0, t_i1]` overlaps; embargo $h_{\text{emb}} = \max(\lceil 0.02T \rceil, L_{\text{feat}} + H_{\max})$ | Serial autocorrelation & label-span leakage in Loop-1 ML |
| **2** | **Combinatorial Purged CV (CPCV)** | $N=10, k=2 \implies 45$ splits, **`9` complete OOS paths**; median net Sharpe **`>= 1.2`** under `1.5×` stress (`>= 1.0` at `2.0×`), 10th-pct $> 0.25$, **`0` losing paths** | Lucky single-path regime timing |
| **3** | **WFO + Untouched Holdout Vault** | Anchored/rolling `6–12m` IS -> `1–2m` OOS (`WFE >= 0.50`, `>= 70%` positive windows); Vault (`15–20%` locked tail, quarterly release freeze) opened ONCE (`Sharpe >= 60%` CPCV med) | Subtle causal time-arrow / scaler leakage |
| **4** | **Deflated Sharpe Ratio (DSR)** | **Per-period** $\widehat{SR}$ (never annualized), ONC clustered $N_{\text{eff}}$ (`>= 1` guard) across cumulative Postgres ledger + `MinTRL` check (`T >= 1,250d`); **`DSR >= 0.95`** (`< 0.85` instant reject) | Multiple-testing bias & non-normal fat tails/skew |
| **5** | **CSCV Probability of Backtest Overfitting** | Evaluated on **regime-stitched portfolio ensemble** (or dynamic block count $S$ ensuring `>= 15–20` active trades/block so zero-trade blocks never corrupt ranks); **`PBO < 0.20`** (strict `< 0.15`), $\mathbb{P}(\text{OOS loss} \mid \text{IS winner}) < 0.15$ | Rank instability / IS-champion OOS decay |
| **6** | **Hansen SPA + Romano-Wolf + Permutation** | Politis-Romano stationary bootstrap ($B=2{,}000$) vs CASH/NIFTY: **`p_SPA < 0.05`**, Romano-Wolf StepM FWER control, `1,000×` circular-shift **`p_perm < 0.05`** | Data snooping & spurious timing coincidence |
| **7** | **1,000-Draw Monte Carlo Stress Suite** | **Bar-mode**: adverse `Open`-to-`VWAP/High` fill shift + `1.5×/2.0×` spread + `±10%/±20%` plateau (`>= 80%` profitable); **L2-mode**: `+100/250/500 ms` latency + `10–15%` passive-fill dropout; NSE tail-shock replay; $\text{Sharpe}_{2\times} > 0.4$, 95th-pct $\text{MDD} \le \text{MDD}_{\text{cap}}$ | Fragile parameter spikes, execution decay, tail insolvency |

### 5.1 Exact Mathematical Specifications & Edge-Case Guards (Stages 1–7)

1. **Stage 1 — Purged & Embargoed K-Fold CV** *(López de Prado, 2018, Ch. 7)*:
   For any test fold $[t_{\text{test,start}}, t_{\text{test,end}}]$:
   - **Purging:** Remove training samples $i$ whose Triple-Barrier label interval overlaps the test span: $[t_{i,0}, t_{i,1}] \cap [t_{\text{test,start}}, t_{\text{test,end}}] \neq \emptyset$.
   - **Embargoing:** Remove training samples immediately following the test fold within $[t_{\text{test,end}}, t_{\text{test,end}} + h_{\text{emb}}]$, where $h_{\text{emb}} = \max(\lceil 0.02\,T \rceil,\; L_{\text{feature}} + H_{\max})$.

2. **Stage 2 — Combinatorial Purged Cross-Validation (CPCV)** *(López de Prado, 2018, Ch. 12)*:
   Partition $T$ into $N$ contiguous chronological blocks and select $k$ test blocks per split (applying Stage 1 purging & embargoing at every boundary):
   $$S(N, k) = \binom{N}{k}, \qquad \varphi(N, k) = \frac{k}{N}\binom{N}{k} = \binom{N-1}{k-1}$$
   With the canonical configuration **`N = 10, k = 2`**, CPCV generates **`45` purged splits** assembling **`9` complete, non-overlapping OOS backtest paths** (requiring `0` losing paths across all `9` paths).

3. **Stage 3 — Anchored/Rolling WFO + Untouched Holdout Vault**:
   Compute **Walk-Forward Efficiency** over sequential expanding (`6–12m`) IS $\to$ (`1–2m`) OOS windows:
   $$\text{WFE} = \frac{\text{OOS Annualized Net Return}}{\text{IS Annualized Net Return}} \ge 0.50$$
   The **Untouched Holdout Vault** (`15–20%` locked tail, ~`6–12` months of a `5`-year dataset) remains path-locked during evolution and is opened **strictly once per quarterly release cohort** (never re-opened nightly).

4. **Stage 4 — Deflated Sharpe Ratio (DSR) & Minimum Track Record Length (`MinTRL`)** *(Bailey & López de Prado, 2014)*:
   > **CRITICAL UNIT & SCIPY RULES:** $\widehat{SR}$ and $V$ MUST be computed on **per-period** returns (daily net returns over $T$ trading days), **never** annualized ($\times \sqrt{252}$), before applying Mertens' standard error. Always compute **raw** sample kurtosis (`scipy.stats.kurtosis(..., fisher=False)`, where Gaussian = `3.0`, never excess kurtosis `0.0`). Guard `N_eff = max(2, N_eff)` when `N_eff <= 1` so `Phi^-1(1 - 1/N_eff)` cannot evaluate to `-inf` (when `N_eff == 1`, `SR_0^* = 0` and DSR reduces to Probabilistic Sharpe Ratio `PSR`).

   Given per-period $\widehat{SR}$, sample skewness $\hat{\gamma}_3$, and raw kurtosis $\hat{\gamma}_4$:
   $$\widehat{\sigma}(\widehat{SR}) = \sqrt{\frac{1 - \hat{\gamma}_3\,\widehat{SR} + \frac{\hat{\gamma}_4 - 1}{4}\widehat{SR}^2}{T - 1}}$$
   Using the cumulative Postgres trial ledger aligned over overlapping calendar dates and clustered via ONC to yield $N_{\text{eff}}$ effective independent trials, cross-trial Sharpe variance $V = \text{Var}(\{\widehat{SR}_m\}_{m=1}^M)$, and Euler-Mascheroni constant $\gamma_{\text{EM}} \approx 0.5772$:
   $$SR_0^* = \begin{cases} 0 & \text{if } N_{\text{eff}} \le 1 \\ \sqrt{V}\left[(1 - \gamma_{\text{EM}})\,\Phi^{-1}\!\left(1 - \frac{1}{N_{\text{eff}}}\right) + \gamma_{\text{EM}}\,\Phi^{-1}\!\left(1 - \frac{1}{N_{\text{eff}}\,e}\right)\right] & \text{if } N_{\text{eff}} > 1 \end{cases}$$
   $$\text{DSR} = \Phi\!\left(\frac{\widehat{SR} - SR_0^*}{\widehat{\sigma}(\widehat{SR})}\right) \ge 0.95, \qquad \text{MinTRL} = 1 + \left[1 - \hat{\gamma}_3\,\widehat{SR} + \frac{\hat{\gamma}_4 - 1}{4}\widehat{SR}^2\right]\left(\frac{\Phi^{-1}(0.95)}{\widehat{SR} - SR_0^*}\right)^2 \le T$$

5. **Stage 5 — Probability of Backtest Overfitting (PBO via CSCV)** *(Bailey, Borwein, López de Prado & Zhu, 2017)*:
   Assemble the $M \times T$ matrix of daily net returns across every evaluated configuration in the trial ledger (evaluated on the **regime-stitched ensemble** or with dynamic even block count $S \in \{8, 12, 16\}$ chosen so every block contains `>= 15–20` active trades and zero-trade blocks are disallowed from rank tie-breaking):
   - Identify IS winner $n^* = \arg\max_{n \in \{1\dots M\}} SR_{\text{IS}}(n)$ and its OOS relative rank $\bar{\omega}_c = \frac{\text{rank}_{\text{OOS}}(n^*)}{M + 1} \in (0, 1)$, logit $\lambda_c = \ln\!\left(\frac{\bar{\omega}_c}{1 - \bar{\omega}_c}\right)$.
   - Gate: $\widehat{\text{PBO}} = \frac{1}{|\mathcal{C}|}\sum_{c \in \mathcal{C}} \mathbb{I}(\lambda_c \le 0) < 0.20$ (`< 0.15` strict production gate).

6. **Stage 6 — Hansen's SPA Test (2005), Romano-Wolf StepM (2005) & Decision Permutation**:
   Define excess daily net return $d_{k,t} = R_{k,t}^{\text{net}} - R_{\text{bench},t}$ (benchmark = `CASH 0%` or `NIFTY 50` / T-bill). Resample $B = 2{,}000$ joint paths using **Politis-Romano (1994) Stationary Block Bootstrap** (expected block length $\approx T^{1/3}$):
   $$T_T^{\text{SPA}} = \max\!\left[0,\; \max_k \frac{\sqrt{T}\,\bar{d}_k}{\hat{\omega}_k}\right], \qquad \mu_k^c = \bar{d}_k \cdot \mathbb{I}\!\left(\frac{\sqrt{T}\,\bar{d}_k}{\hat{\omega}_k} \le -\sqrt{2\ln\ln T}\right)$$
   Pair with **Romano-Wolf StepM** FWER control and **Circular-Shift Decision Permutation** (`1,000` random circular shifts of the position vector; require $p_{\text{SPA}} < 0.05$ and $p_{\text{perm}} < 0.05$).

7. **Stage 7 — 1,000-Draw Monte Carlo Friction, Dropout & Parameter-Plateau Stress**:
   - **Bar-Mode Adverse Fill Stress (MVP):** Shift entry/exit fills adversely from `Open` toward `High/Low` (`Open + α*(High - Open)` on buys) + `1.5×`/`2.0×` spread and fee scaling.
   - **L2-Mode Latency & Queue Stress (Stage 2):** `+100 ms`, `+250 ms`, `+500 ms` execution delays and `10%–15%` random dropout of winning passive limit fills (while keeping losing fills).
   - **Parameter Plateau Jitter:** `500` simultaneous draws perturbing all continuous genes by `±10%` and `±20%` (`>= 80%` of `±10%` neighbors must remain net profitable).
   - **NSE Tail-Shock Replay:** Historical gap-down / high-VIX stress replays (e.g., June 4, 2024 election shock) validating zero-debt survival and stop behavior.

---

## 6. `ML-Stage 2` Roadmap: Offline RL (IQL) & Semantic GRPO Alignment

The platform deliberately launches **MVP (`Stage 1`)** without end-to-end RL entry networks so the system reaches verifiable, sub-millisecond production reliability first:

- **Stage 1 MVP (Launch Baseline):** Deterministic OHLCV rule baselines (`MIS` vs `CNC` benchmark) + optional single calibrated LightGBM Meta-Labeler + 6-State HMM/Parkinson Vol forecaster.
- **`ML-Stage 2` (`>= 50,000` Logged Shadow Trades):** Introduce **Offline RL (Implicit Q-Learning — IQL)** trained strictly on logged shadow trajectories for **exit timing, trailing-stop tightening, and dynamic sizing** inside `RiskGovernor` bounds—never unconstrained entry discovery.
- **`ML-Stage 2+` (Local Mumbai GPU SLM Specialization, `>= ₹50L+` AUM):** Introduce **GRPO / GSPO** with `Trade-R1` **Dynamic-Effect Semantic Reward** $\mathcal{G}(r, s)$ to fine-tune an open-weight `8B` decision/gating model (`NVIDIA Nemotron 3.5 Decision`, see [03 — Multi-Model Architecture](./03-multi-model-architecture.md)) on NSE corporate announcements.

---

## 7. References & Cross-Links

### Architecture Cross-References
- [01 — Market Microstructure, Kite & SEBI](./01-market-microstructure-kite-sebi.md)
- [03 — Multi-Model Architecture (Conditional Future)](./03-multi-model-architecture.md)
- [04 — Unified Harness & NSE Simulator](./04-trading-harness-simulator.md)
- [05 — Zero-Debt Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md)
- [06 — Codebase Audit, Change Proposal & Backlog](./06-codebase-audit-and-roadmap.md)
- [07 — Operations & Incident Runbook](./07-operations-runbook.md)
- [08 — Historical Data, Licensing & Cost Feasibility](./08-historical-data-licensing-and-tco.md)
- [09 — Database Schema & Architecture Decision Records](./09-database-schema-and-adr.md)

### Verified Scientific Literature
- **Microstructure & Financial ML:** Cont, Kukanov & Stoikov (2014), *The Price Impact of Order Book Events*, J. Financial Econometrics 12(1):47–88; Stoikov (2018), *The Micro-Price: A High-Frequency Estimator of Future Prices*, Quantitative Finance; López de Prado (2018), *Advances in Financial Machine Learning* (Wiley).
- **RL & Reward Shaping:** Moody & Saffell (1998, NeurIPS; 2001, IEEE TNN), *Learning to Trade via Direct Reinforcement*; Schulman et al. (2017), *PPO*; Haarnoja et al. (2018), *SAC*; Kumar et al. (2020), *CQL*; Kostrikov et al. (2022), *IQL*; *MetaTrader / Bilevel RL* (`arXiv:2505.12759`); *Decision Transformers vs CQL/IQL* (`arXiv:2511.16475`); *Trading-R1* (`arXiv:2509.11420`); *Alpha-R1* (`arXiv:2512.23515`); *Trade-R1* (`arXiv:2601.03948`, Jan 2026); *DeepSeekMath Meets Order Book: GRPO & GSPO* (`arXiv:2605.25527`, May 2026).
- **Quality-Diversity, Evolution & LLM Agents:** Hansen & Ostermeier (2001), *CMA-ES*; Mouret & Clune (2015), *MAP-Elites*; Fontaine & Nikolaidis (2023), *CMA-MAE* (`arXiv:2205.10752`); DeepMind *AlphaEvolve* (`arXiv:2506.13131`); Microsoft *R&D-Agent-Quant* (`arXiv:2505.15155`, NeurIPS 2025); *Optimal Execution MAP-Elites + PPO* (`arXiv:2601.22113`); *QuantaAlpha* (`arXiv:2602.07085`, 2026); *Toward Reliable Evaluation of LLM-Based Financial MAS* (`arXiv:2603.27539`, Mar 2026); Abdi et al. (ACL 2026 Short #18), *Evolutionary Strategies at Scale Lead to Catastrophic Forgetting*; Zhao & Sha *GoAnt* (`arXiv:2609.08719`, Sep 2026); *CMA-MAPPO* (`arXiv:2612.14101`).
- **Anti-Overfitting Statistics:** Politis & Romano (1994), *Stationary Bootstrap*; White (2000), *Reality Check*; Hansen (2005), *SPA Test*; Romano & Wolf (2005), *StepM*; Bailey & López de Prado (2014), *Deflated Sharpe Ratio*; Bailey, Borwein, López de Prado & Zhu (2017), *PBO / CSCV*.
