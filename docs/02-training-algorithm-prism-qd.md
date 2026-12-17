# Training Algorithm & Validation Architecture: PRISM-QD

> **Scope & Status:** Target design blueprint for Decision **D3** (**PRISM-QD**) on NSE Cash Equities via Zerodha Kite Connect. All code paths under `app/evolution/`, `app/harness/`, and `app/risk/` referenced in backticks represent target modules to be built against the existing Day 1 market-data foundation in [`../app/service.py`](../app/service.py), [`../app/candle_engine.py`](../app/candle_engine.py), [`../app/models.py`](../app/models.py), and [`../app/state_manager.py`](../app/state_manager.py).

---

## Executive Summary (Decision D3)

To train an autonomous NSE trading system that survives real post-April 2026 Zerodha/NSE friction (`~12–18 bps` MIS round-trip, `~28–35 bps` CNC round-trip) under a strict capital-preservation mandate (`95%` ratcheting CPPI floor, `-1.0%` daily loss kill-switch, `-3%` half-size / `-5%` hard drawdown halt, zero debt), **neither pure supervised/RL prediction (Idea A) nor pure genetic/LLM search (Idea B) succeeds alone**:

- **Pure Idea A failure mode:** Raw next-price MSE/directional classification optimizes an economically meaningless objective that ignores asymmetric payoffs, path-dependent stops, and NSE fee hurdles. Unconstrained off-policy RL (`SAC`/`TD3`/`DDPG`) routinely churns `46×–326×` equity/year, guaranteeing ruin under Zerodha brokerage + STT.
- **Pure Idea B failure mode:** Blind genetic or LLM-driven search over technical indicators rapidly explodes the effective number of trials ($N_{\text{eff}}$), discovering brittle needle-in-a-haystack optima that collapse out-of-sample, or succumbs to LLM consensus bias and reasoning traps (`arXiv:2609.08719`, `arXiv:2603.27539`).

**PRISM-QD** (*Predictive Regime-conditioned Inference & Semantically-guided MAP-Elites Quality-Diversity*) resolves both failure modes by separating **what is genuinely predictable** from **what requires structural search**:

1. **Idea A (Predictive World Model — Loop 1):** Fast, calibrated, causal ML models (`<1–3 ms` ONNX/LightGBM) predict the stationary variables that exhibit stable signal-to-noise on NSE: **6-state market regime**, **next-30m Parkinson volatility**, **L2 OBI / Micro-Price / OFI micro-drift** from [`Tick.depth`](../app/models.py#L18), and **calibrated meta-labeling probabilities** $q_t = \mathbb{P}(\Pi_{\text{net}} > 0 \mid \mathbf{x}_t, s_t)$ trained on **Cost-Adjusted Triple-Barrier labels**.
2. **Idea B (Quality-Diversity Evolution — Loop 2):** Frontier reasoning LLMs (`Claude Opus 5.5`, `Claude Fable 5.2`, `GPT-6.2 Sol`, `Gemini 4 Carbon` offline) and `CMA-MAE` evolve compact, human-auditable `StrategyGenome` policies (`<= 10` free numeric genes, AST depth `<= 3`) inside a label-free **MAP-Elites archive** indexed by `(Regime × Horizon × Turnover/Risk Bin)`—with an explicit **`CASH_ONLY` sentinel** per cell so any niche without statistically proven net alpha stays in cash.
3. **7-Stage Statistical Validation Firewall & Live Shadow Arena (Loops 3–4):** Every candidate must pass Purged & Embargoed K-Fold, `N=10, k=2` CPCV (`9` OOS paths), Anchored/Rolling WFO (`WFE >= 0.50`) + Untouched Holdout Vault, per-period `DSR >= 0.95`, CSCV `PBO < 0.20`, Hansen SPA (`p < 0.05`) + Romano-Wolf + Circular-Shift Permutation (`p < 0.05`), and `1,000`-draw Monte Carlo execution/plateau stress before entering the live-tick Shadow Paper Arena (`>= 15–20` NSE sessions, `>= 50` paper trades across `>= 2` volatility regimes) and gated `10% -> 25% -> 50% -> 100%` Canary promotion.

> [!IMPORTANT]
> **Mandatory Codebase Prerequisite Before Any Model Training:** [`CandleAggregator.apply_tick`](../app/candle_engine.py#L45-L75) currently executes `candle.volume += tick.volume` (line `72`), while [`KiteMarketDataAdapter.normalize_tick`](../app/adapters.py#L103-L130) maps Kite's **cumulative daily** `total_volume_traded` into `Tick.volume` (line `122`). Summing cumulative daily volume on every ~1 Hz tick inflates `1m`/`5m`/`15m` volumes by **~60×–10,000×**, severely corrupting VWAP, volume z-score, OFI, and bar participation features. Per-tick delta volume ($\max(0, V_t - V_{t-1})$) and raw 5-level `Tick.depth` persistence MUST be fixed before generating Loop 1 training datasets (see [`./06-codebase-audit-and-roadmap.md`](./06-codebase-audit-and-roadmap.md)).

---

## 1. Next-State Prediction + Reward (Idea A): Reality Check, NSE Targets & RL Comparison

### 1.1 Why Naive Next-Price Prediction & High-Frequency Churn Lose on NSE

1. **Payoff Asymmetry vs. Hit Rate:**
   Expected net PnL per round-trip trade is:
   $$\mathbb{E}[\Delta \Pi_{\text{net}}] = p\,\bar{W} - (1-p)\,\bar{L} - c_{\text{RT}}$$
   A classifier boasting `60%` directional accuracy loses money whenever adverse tail moves exceed clipped gains. For example, with $p = 0.60$, $\bar{W} = 10\text{ bps}$, $\bar{L} = 18\text{ bps}$, and $c_{\text{RT}} = 15\text{ bps}$:
   $$\mathbb{E}[\Delta \Pi_{\text{net}}] = 0.60(10) - 0.40(18) - 15 = -16.2\text{ bps/trade}$$
   Standard MSE and cross-entropy next-bar objectives ignore path dependency (intra-bar stop-outs before target hit), spread crossing, and left-tail skewness.

2. **Post-April 1, 2026 Zerodha / NSE Transaction Cost Hurdle:**
   Reflecting the Union Budget 2026–27 F&O STT hike (effective **1 April 2026**) and Zerodha's verified late-2026 charge schedule (detailed in [`./01-market-microstructure-kite-sebi.md`](./01-market-microstructure-kite-sebi.md)):
   - **Equity Intraday (`MIS`) — Primary Sleeve:** Brokerage `min(0.03%, ₹20)`/order (cap hits at `₹66,667`/leg); STT `0.025%` sell only; NSE txn `0.00307%` both sides; SEBI `₹10/cr`; GST `18%` on `(brokerage + NSE + SEBI)`; Stamp `0.003%` buy only.
     - `₹1,00,000` notional: `₹82.68` statutory + brokerage (**`8.27 bps`**) + spread (`2–5 bps` Nifty 50) + slippage (`2–5 bps`) = **`~12–18 bps` all-in round-trip**.
     - `₹25,000` notional: `₹26.57` statutory + brokerage (**`10.63 bps`**) -> **`~15–21 bps` all-in**.
     - Asymptotic floor ($N \to \infty$): **`3.55 bps`** statutory + spread/slippage.
   - **Equity Delivery (`CNC`) — Optional Swing Sleeve:** `₹0` brokerage, `0.10%` STT **buy & sell** (`20 bps`), `0.015%` buy stamp, NSE/SEBI/GST + `₹15.34` CDSL DP charge per sell scrip/day -> `₹237.82` (`23.78 bps`) @ `₹1L`, `₹70.96` (`28.38 bps`) @ `₹25k`, **`~28–35 bps` all-in** (`22.25 bps + ₹15.34` floor).
   - **NSE Futures (Post-Apr 2026 Reference):** Sell STT hiked 2.5× to **`0.05%`** (`5.66 bps` floor; `₹895.52` / `5.97 bps` @ `₹15L` lot) -> now structurally *more* expensive in statutory floor than Equity MIS (`3.55 bps`).
   - **NSE Options (Post-Apr 2026 Reference):** Sell STT hiked to **`0.15%`** on premium (`23.71+ bps` statutory floor + `50–150+ bps` option spreads).
   - **HFT Mathematical Impossibility on Retail Kite:** Kite Connect streams ~1 Hz snapshot ticks (`~50–800 ms` relay variance) and enforces **`10 OPS`**, **`400 orders/min`**, and **`5,000 orders/day`** hard limits alongside SEBI's `10 OPS` exchange-registration ceiling. At Nifty 50 intraday volatility ($\sigma_{1\text{min}} \approx 5\text{–}10\text{ bps} \implies \sigma_{1\text{s}} \approx 0.6\text{–}1.3\text{ bps}$), sub-minute price variance is **8×–15× smaller** than the `~12–18 bps` MIS hurdle. Consequently, **Decision D1** targets **5–15 selective long-only 1× cash-backed `MIS` trades/day** on **`5m–30m` horizons** (plus optional `CNC` swing), gated by **Decision D2**'s **`>= 3.0×` round-trip cost expected-edge rule** (`>= 36–54 bps` expected move).

3. **Non-Stationarity & NSE Intraday Seasonality:**
   NSE equities exhibit strong U-shaped intraday volatility (`09:15–09:45 IST` open imbalance, `11:30–13:30 IST` low-volume chop, `14:30–15:15 IST` MIS square-off cascade, `15:30–15:40 IST` Closing Auction Session on F&O stocks), GARCH volatility clustering, and macro/RBI/expiry jumps. Fixed-horizon unnormalized targets conflate low-vol noise with regime breakouts.

### 1.2 Five Exploitable Predictive Targets on NSE

Instead of predicting raw $P_{t+1} - P_t$, Loop 1 trains calibrated, fast-inference (`<1–3 ms` ONNX/LightGBM) models on five stationary, cost-aware targets grounded in [`Tick.depth`](../app/models.py#L18) and closed OHLCV bars from [`CandleAggregator`](../app/candle_engine.py#L10-L89):

| # | Predictive Target | Exact Mathematical Formulation | Why It Works on NSE & Maps to `Trading-bot` |
|---|---|---|---|
| **1** | **Cost-Adjusted Triple-Barrier Labels** *(López de Prado, 2018)* | Estimate dynamic 5m volatility $\sigma_t$ (Garman-Klass / Parkinson EWMA). Set upper profit barrier $u_t = \max(k_{\text{pt}}\sigma_t,\; \kappa_{\min} c_{\text{RT}})$ with $\kappa_{\min} \ge 3.0$, lower stop barrier $d_t = k_{\text{sl}}\sigma_t$, and vertical expiry $t + H$. Label $y_t \in \{+1, -1, 0\}$ by first barrier touched; weight rows by **sample uniqueness** $w_i$ (average $1/\text{concurrency}_t$) to remove overlapping-label bias. | Enforces path-dependent stop/target realism and guarantees every `+1` label clears full 2026 Zerodha RT friction by $\ge 3.0\times$. |
| **2** | **Calibrated Meta-Labeling** *(López de Prado, 2018)* | Primary `StrategyGenome` emits candidate side $s_t \in \{0, +1\}$ (long-only per D1). Secondary isotonic/Platt-calibrated LightGBM/ONNX classifier predicts $q_t = \mathbb{P}(\Pi_{\text{net}} > 0 \mid \mathbf{x}_t, s_t)$. Size factor $m_t = s_t \cdot f(q_t)$, forcing **`CASH` ($m_t = 0$)** whenever $q_t < q^*$ or $\hat{\mathbb{E}}[\Delta\Pi_{\text{net}}] < 3.0\,c_{\text{RT}}$. | Decouples *directional hypothesis* (high recall) from *precision & bet-sizing*; directly implements D2's "default to CASH on low conviction". |
| **3** | **L2 OBI, Micro-Price & OFI** *(Cont, Kukanov & Stoikov, 2014; Stoikov, 2018)* | Directly computed from `MODE_FULL` 5-level [`Tick.depth`](../app/models.py#L18):<br>$\text{OBI}_t^{(L)} = \dfrac{\sum_{\ell=1}^L w_\ell(V_\ell^b - V_\ell^a)}{\sum_{\ell=1}^L w_\ell(V_\ell^b + V_\ell^a)}$<br>$P_{\text{micro},t} = \dfrac{V_1^b P_1^a + V_1^a P_1^b}{V_1^b + V_1^a}$<br>$\text{OFI}_t = \sum_{n \in \Delta t} (\Delta W_n^b - \Delta W_n^a)$ | Cont et al. (2014) showed OFI explains `~65%` of short-horizon price variance vs `~32%` for trade imbalance. On non-colocated ~1 Hz Kite feeds, used strictly for **execution micro-timing & adverse-selection vetoing** (entry limit placement, meta-label feature)—never latency-arb HFT. |
| **4** | **6-State Latent Market Regime & Parkinson Vol Forecaster** | Gaussian/Student-$t$ HMM + Bayesian Online Changepoint + LightGBM forecasting next-30m Parkinson volatility $\hat{\sigma}_{30\text{m}}$, spread quantile, and posterior state vector $\mathbf{p}_{\text{reg},t} \in \Delta^5$ over `{TREND_LOWVOL, TREND_HIGHVOL, MEANREV_LOWVOL, MEANREV_HIGHVOL, CHOP_FLAT, OPEN_GAP}`. | Volatility & liquidity are vastly more predictable ($R^2 \approx 0.3\text{–}0.6$) than raw directional returns ($R^2 < 0.01$). Drives MAP-Elites specialist routing & risk scaling. |
| **5** | **Heteroscedastic Net Return & Uncertainty** | Quantile GBDT / Heteroscedastic loss outputting $(\hat{\mu}_t, \hat{\sigma}_t)$ over horizon $H \in [5\text{m}, 30\text{m}]$. Trade allowed only if lower confidence bound $\hat{\mu}_t - z_\alpha\hat{\sigma}_t > 3.0\,c_{\text{RT}}$. | Directly enforces uncertainty-aware capital preservation during spread/volatility expansion. |

Where $\Delta W_n^b$ and $\Delta W_n^a$ in OFI track changes in best bid/ask depth queues across consecutive ticks:
$$\Delta W_n^b = \mathbb{I}(P_n^b \ge P_{n-1}^b) V_n^b - \mathbb{I}(P_n^b \le P_{n-1}^b) V_{n-1}^b, \qquad \Delta W_n^a = \mathbb{I}(P_n^a \le P_{n-1}^a) V_n^a - \mathbb{I}(P_n^a \ge P_{n-1}^a) V_{n-1}^a$$

### 1.3 Reinforcement Learning Algorithms Comparison (2024–2026 State of the Art)

Recent reproducibility audits (`RL-pricing` Nov 2026; `MetaTrader`, `arXiv:2505.12759`) show naive end-to-end RL trained on raw prices frequently underperforms `1/N` or destroys capital via turnover churning (`46×–326×` equity/yr for unconstrained `SAC`/`TD3`/`DDPG`). RL adds real value only when constrained to **structured execution/meta-gating action spaces** or **aligned LLM reasoning**:

| Algorithm | Key Literature | Mechanism | Strengths for NSE Trading | Failure Modes & Risks | Role in PRISM-QD |
|---|---|---|---|---|---|
| **PPO** | Schulman et al. (2017); `arXiv:2601.22113` (Jan 2026) | On-policy clipped surrogate objective + GAE value critic | Stable policy updates; `arXiv:2601.22113` showed PPO-CNN reduced arrival slippage `59%` vs VWAP | High sample complexity; prone to single-path overfitting unless domain-randomized over CPCV blocks | Secondary Phase 2+ option for execution slicing / position-sizing schedules |
| **SAC** | Haarnoja et al. (2018) | Off-policy maximum-entropy actor-critic | Smooth continuous allocation; sample-efficient replay buffer | Severe turnover churning (`46×–326×`/yr) & Q-value overestimation across regime shifts | **Rejected** for entry discovery; viable only with heavy $\Delta q_t$ cost penalties |
| **Offline RL (CQL / IQL)** | Kumar et al. (2020); Kostrikov et al. (2022); `arXiv:2505.12759` | Learns strictly from logged trajectories; CQL penalizes OOD Q-values; IQL uses expectile regression without querying OOD actions | Zero unsafe live exploration; directly trains on logged Shadow Arena fills & risk-governed stops | Over-conservatism or distribution-shift collapse when live regime leaves offline support (`arXiv:2505.12759`) | **Phase 2 Primary RL:** exit / trailing-stop & sizing refinement after `>= 50,000` Shadow Arena trades |
| **Decision Transformer (DT)** | Chen et al. (2021); `LoRA-DT` (`arXiv:2411.17900`); `arXiv:2511.16475` | Autoregressive sequence modeling conditioned on Return-to-Go (RTG) | Supervised cross-entropy stability (no Bellman divergence); explicit target conditioning | Cannot stitch suboptimal trajectories well; high RTG prompts trigger OOD hallucination in stochastic markets | Experimental offline sequence baseline only (inferior to calibrated GBDT + IQL) |
| **GRPO / GSPO** | Shao et al. (2024); `Trading-R1` (`arXiv:2509.11420`); `Alpha-R1` (`arXiv:2512.23515`); `Trade-R1` (`arXiv:2601.03948`); `arXiv:2605.25527` | Critic-free group-relative advantage $\hat{A}_i = \frac{r_i - \text{mean}(\mathbf{r})}{\text{std}(\mathbf{r})}$; GSPO uses sequence-level importance ratios | Eliminates noisy value-critic in low-SNR finance; `arXiv:2605.25527` beat PPO & Q-learning on OFI PnL/drawdown; `Alpha-R1` hit OOS Sharpe `1.62` (S&P 500) / `2.23` (CSI 300) | Pure outcome-only GRPO induces **reward hacking** (`>22%` hallucination in `Trade-R1` without process verification); requires GPU fine-tuning for SLMs | **Phase 2+ SLM RL:** fine-tuning open-weight `Nemotron 3.5 Decision` / 7B–8B semantic factor/event gate |

### 1.4 Exact Reward Function Formulations

1. **Differential Sharpe Ratio (`DSR-RL`)** *(Moody & Saffell, 1998, 2001)* — step-wise online gradient of Sharpe with EMA decay $\eta \in (0.005, 0.05)$:
   $$A_t = A_{t-1} + \eta(R_t - A_{t-1}), \qquad B_t = B_{t-1} + \eta(R_t^2 - B_{t-1})$$
   $$D_t = \frac{B_{t-1}\Delta A_t - \frac{1}{2}A_{t-1}\Delta B_t}{\left(B_{t-1} - A_{t-1}^2 + \epsilon\right)^{3/2}}$$
   *Caveat:* Penalizes upside breakout variance symmetrically with downside losses and becomes numerically noisy when $B_{t-1} \approx A_{t-1}^2$.

2. **Differential Downside Deviation / Sortino Ratio** *(Moody & Saffell, 2001)* — penalizes *only* negative returns ($DD_t^2 = DD_{t-1}^2 + \eta(\min(R_t, 0)^2 - DD_{t-1}^2)$):
   $$D_t^{\text{Sortino}} = \begin{cases} \dfrac{R_t - \frac{1}{2}A_{t-1}}{DD_{t-1} + \epsilon} & \text{if } R_t > 0 \\[8pt] \dfrac{DD_{t-1}^2\left(R_t - \frac{1}{2}A_{t-1}\right) - \frac{1}{2}A_{t-1} R_t^2}{\left(DD_{t-1}^2 + \epsilon\right)^{3/2}} & \text{if } R_t \le 0 \end{cases}$$

3. **Asymmetric Drawdown-Penalized Fee-Adjusted PnL (Recommended for Strict Capital Preservation):**
   Let $R_t^{\text{net}} = q_{t-1} r_t - c_{\text{RT}}(|\Delta q_t|, \text{spread}_t, \text{fees})$ and running drawdown $DD_t = 1 - E_t / \max_{s \le t} E_s$:
   $$r_t^{\text{cap}} = R_t^{\text{net}} - \lambda_{\text{loss}}\max(0, -R_t^{\text{net}})^\beta - \lambda_{\text{dd}}\max(0, DD_t - DD_{\text{soft}})^2 - \lambda_{\text{var}}\hat{\sigma}_t^2 q_t^2 - \lambda_{\text{turn}}|\Delta q_t| c_{\text{RT}}$$
   with $\lambda_{\text{loss}} \in [1.5, 2.5]$, $\beta \in [1.0, 1.5]$, and $DD_{\text{soft}} = 0.02$ (`2%` soft onset ahead of `-3%` half-size / `-5%` hard halt). Episode terminal shaping adds $\gamma_{\text{cal}} \cdot \frac{\text{CAGR}}{\max(\text{MDD}, 0.02)}$.

4. **Dynamic-Effect Semantic Reward (`Trade-R1`, `arXiv:2601.03948`, Jan 2026)** *(for Phase 2+ LLM/SLM GRPO)*:
   Given realized cost-adjusted return $r$ and triangular RAG verification consistency score $s \in [0, 1]$ (Factuality $\times$ Deduction $\times$ Evidence-Decision consistency):
   $$\mathcal{G}(r, s) = \begin{cases} r \cdot (0.5 + s) & \text{if } r > 0 \\ r \cdot (2 - s) & \text{if } r \le 0 \end{cases}$$
   Dampens lucky ungrounded noise (0.25× gradient variance as $s \to 0$) while doubling penalties on hallucinated losses—cutting reasoning hallucination from `>22%` to `0.12%` with strong cross-market transfer.

---

## 2. Natural Selection & Evolutionary Search (Idea B)

### 2.1 Comparative Analysis of Evolutionary & Agentic Paradigms (2024–2026)

| Paradigm | Key Literature | Mechanism | Strengths for NSE Trading | Weaknesses / Overfitting Risks |
|---|---|---|---|---|
| **CMA-ES** | Hansen & Ostermeier (2001); `CMA-MAPPO` (`arXiv:2612.14101`) | Adapts mean $\mathbf{m}$, step-size $\sigma$, and covariance $\mathbf{C}$ over $\theta \in \mathbb{R}^d$ | Best derivative-free optimizer for $d \le 50$ continuous risk/threshold genes; scale/rotation invariant | Collapses to a single optimum (destroys regime diversity); cannot edit discrete AST/DSL structure |
| **Genetic Algorithms / NSGA-II** | Deb et al. (2002) | Population crossover/mutation + non-dominated Pareto sorting + crowding distance | Optimizes conflicting objectives (Sharpe vs MDD vs Turnover); handles mixed discrete/continuous genes | Premature convergence & parameter bloat without strict parsimony and archive niches |
| **MAP-Elites / CMA-MAE / `GoAnt`** | Mouret & Clune (2015); Fontaine & Nikolaidis (`CMA-MAE`, `arXiv:2205.10752`); `arXiv:2601.22113`; **`GoAnt`** (`arXiv:2609.08719`, Sep 2026) | Quality-Diversity (QD) archive retaining best elites per behavioral cell. `CMA-MAE` anneals cell thresholds; **`GoAnt`** uses **label-free descriptors** (turnover, spread, AST depth, autocorr) + isolated Explorer/Exploiter/Connector islands + Queen budget dispatcher | **Ideal for non-stationary NSE regimes:** preserves specialist strategies across trend, mean-reversion, chop, and open-gap niches; `GoAnt` beat alpha baselines by `57%–97%` and retained `64%–67%` IS quality OOS (`2023–2026` data) | Requires strictly **label-free** cell axes (zero future-return leakage) and accurate online regime routing |
| **PBT / PB2** | Jaderberg et al. (2017); Parker-Holder et al. (2020) | Asynchronous worker copying & hyperparameter perturbation across rolling windows | Adapts neural RL learning rate & entropy dynamically | Weight copying across regimes causes **catastrophic forgetting** (`ACL 2026 Short #18` shows dense ES forgets much faster than KL-regularized GRPO) |
| **LLM-Guided Code / Config Evolution** | DeepMind **`AlphaEvolve`** (`arXiv:2506.13131`); Microsoft **`RD-Agent(Q)`** (`arXiv:2505.15155`, NeurIPS 2025); **`QuantaAlpha`** (`arXiv:2602.07085`, Feb–Dec 2026); **`EvoPrompt`** (ICLR 2024); `arXiv:2511.18850` | Frontier LLM proposes semantic hypotheses and mutates/crosses over DSL expressions or configs inside a QD program DB (`RD-Agent(Q)` splits Research & Co-STEER Dev; `QuantaAlpha` enforces trajectory-level hypothesis-code consistency) | Explores *structural* space unreachable by numeric optimizers; `RD-Agent(Q)` achieved `~2×` ARR with `70%` fewer factors; `QuantaAlpha` transferred CSI 300 factors to S&P 500 (`+19.1%` excess) | **Execution Trap & Reasoning Trap** (`arXiv:2609.08719`): naive LLM coordinators suffer consensus homogenization and overfit frictionless proxies unless bound to cost-realistic sims & QD islands |
| **Multi-Agent Debate / Memory (MAS)** | **`FinMem`** (`arXiv:2311.13743`); **`FinCon`** (`arXiv:2407.06567`); **`TradingAgents`** (`arXiv:2412.20138`) | Layered memory decay, verbal manager-analyst reinforcement, Bull/Bear debate | Useful for qualitative offline post-mortem critique & macro/news veto rubrics | **Severe Reproducibility Warning (`arXiv:2603.27539`, Mar 2026):** Auditing `12` MAS frameworks showed **none passed `>2/5` evaluation criteria**, and `FinMem`'s `+23.26%` MSFT return **flipped to `-22.04%`** under slight window + transaction-cost shifts! **Never** place live MAS debates in intraday execution loops. |

### 2.2 Bounded `StrategyGenome` Specification

To support **both** frontier LLM structural mutation (offline) **and** `<0.2 ms` deterministic compiled execution (live) while capping degrees of freedom:

```python
# Target module: app/harness/genome.py (strictly bounded complexity: <= 10 free numeric genes, AST depth <= 3)
class StrategyGenome(BaseModel, frozen=True):
    genome_id: UUID
    generation: int
    parent_ids: tuple[UUID, ...]
    creation_mode: Literal["seed", "llm_explore", "llm_crossover", "cma_mae_refine"]
    compiled_policy_version: str
    threshold_profile_id: str              # Calibration profile bound to pinned Tier-2 model (e.g. jev-1.16.0)

    # Label-free MAP-Elites niche indexing
    niche_target: NicheTarget              # market_regime (6 states), horizon_class (MIS_5M | MIS_15M | CNC_SWING), turnover_bin
    product: Literal["MIS", "CNC"] = "MIS" # Long-only 1x cash-backed (D1)
    symbols: tuple[str, ...]               # Subset of settings.instruments

    # Compiled Signal AST (zero eval()/exec(); pure arithmetic/comparison ops, depth <= 3, <= 10 numeric genes)
    primary_family: Literal[
        "vwap_reversion",
        "orb_breakout",
        "ofi_momentum",
        "ema_pullback",
        "vol_compression_break",
        "cash_only",                       # Hard-coded CASH_ONLY sentinel baseline per archive cell!
    ]
    feature_weights: dict[str, float]      # L1-normalized, max 5 stationary features (ofi_z, microprice_drift, atr_ratio, rsi_norm, vwap_z, rel_vol)
    entry_threshold: float                 # Bounded [0.5, 3.0]
    meta_prob_min: float                   # Calibrated Loop-1 ONNX threshold q* in [0.52, 0.80]

    # Execution & Soft-Risk Genes (RiskGovernor enforces effective = min/tighter against immutable HardRiskLimits)
    min_edge_to_cost_ratio: float          # >= 3.0x exact 2026 Zerodha RT cost + spread + modeled slip (D2)
    sl_atr_mult: float                     # Bounded [0.75, 2.50]
    tp_atr_mult: float                     # Bounded [1.25, 4.50] (enforced tp >= 1.2 * sl unless verified mean-rev)
    breakeven_lock_r: float                # Moves SL to entry + RT_cost + 1 tick once +0.5R reached [0.50, 1.50]
    max_hold_bars: int                     # Vertical triple-barrier expiry [3, 45]
    order_style: Literal["PASSIVE_LIMIT_MICRO", "JOIN_BBO", "IOC_MARKETABLE"]
    cooldown_bars: int                     # Post-loss cooldown [2, 20]

    # Tier-2 Async Semantic Veto Gene ONLY (NEVER evaluated on live tick thread)
    regime_veto_rubric: str                # Compact EvoPrompt/FinCon rubric passed to Jev 1.16 / Gemini Decision 2
```

### 2.3 Multi-Objective Fitness Function & Hard Disqualification Gates

PRISM-QD never optimizes raw PnL or raw unadjusted Sharpe. Every candidate genome passes through **Hard Disqualification Gates (Fitness = $-\infty$)** followed by **Multi-Objective MAP-Elites (MOME)** Pareto + Plateau-Adjusted scalarized ranking within each cell:

1. **Hard Disqualification Gates ($\text{Fitness} = -\infty$):**
   - Any zero-debt, negative-cash, short-sale, leverage `> 1.0×`, or unsquared `MIS` position past `15:15 IST` violation.
   - Trade count $N_{\text{trades}} < N_{\min}$ across validation folds ($N_{\min} = 60$ for intraday `MIS`; $N_{\min} = 30$ for `CNC` swing—eliminates lucky 3-trade outliers).
   - Worst fold / path max drawdown $\text{MDD} > \text{MDD}_{\text{cap}}$ (strictly capped by `5.0%` account hard limit).
   - Profit-to-Fee Ratio $\frac{\text{Gross Profit}}{\text{Total Fees + Slippage}} < 1.8$ (eliminates fee churners).
   - Daily trade cadence exceeding the D2 cap (`<= 15–25` trades/day) or client throttle (`> 5 OPS`).

2. **Multi-Objective Pareto Vector $\mathbf{F}(g)$ & Plateau-Adjusted Scalar Niche Score $S(g)$:**
   $$\mathbf{F}(g) = \Big(\; \widetilde{SR}_{\text{net}}^{\text{CPCV}},\;\; \text{Sortino}_{\text{net}},\;\; -\text{MDD}_{\text{worst}},\;\; \text{FeeEff},\;\; \text{Plateau}(g) \;\Big)$$
   where **Parameter-Neighborhood Stability** measures resistance to parameter jitter across $\pm 10\%$ perturbations $\mathcal{N}_{0.10}(g)$:
   $$\text{Plateau}(g) = \frac{\min_{\delta \in \mathcal{N}_{0.10}(g)} SR_{\text{net}}(g + \delta)}{\max\!\big(SR_{\text{net}}(g),\; \epsilon\big)} \in [0, 1]$$
   Within each cell, candidates along the Pareto frontier are ranked by the **Deflated Plateau-Adjusted GT-Score** (`arXiv:2609.08719`):
   $$S(g) = \text{median}_{\text{CPCV}}\!\left(\text{Sortino}_{\text{net}}\right) \cdot \sqrt{\text{Plateau}(g)} - \lambda_1\,\text{MDD}_{95} - \lambda_2\,\frac{\text{Complexity}(g)}{C_{\max}} - \lambda_3\,\max\!\Big(0,\; \rho_{\max}(g, \mathcal{A}) - 0.65\Big)$$
   where $\rho_{\max}(g, \mathcal{A})$ penalizes return correlation `> 0.65` with existing archive elites to preserve behavioral diversity.

### 2.4 Six Structural Defenses Against Evolutionary Overfitting

1. **Cumulative Postgres Trial Ledger (Zero Hidden Trials):** Every mutated, crossed-over, or CMA-refined genome—including discarded failures—is permanently logged in Postgres (`genomes` and `generation_lineage` in [`../storage/postgres/schema.sql`](../storage/postgres/schema.sql)). Effective independent trials $N_{\text{eff}}$ are computed across the *entire* cumulative ledger via Optimal Number of Clusters (ONC) correlation clustering (López de Prado & Lewis, 2019).
2. **Label-Free QD Descriptors (`GoAnt`, `arXiv:2609.08719`):** Archive coordinates use strictly ex-ante or label-free structural/behavioral properties (target regime mask, horizon class, realized turnover bin, AST complexity, signal autocorrelation)—never future return quantiles.
3. **Multi-Fold + Perturbed Fitness Evaluation:** Fitness inside evolution is scored on the **lower quartile** across purged time blocks evaluated under both `1.0×` and `1.5×` slippage + `+100 ms` latency injection—never the best fold or mean.
4. **Strict Parsimony & Search-Budget Caps:** Hard cap of `<= 10` free numeric genes and AST depth `<= 3`; bounded search budget (`15–25` generations × `40–60` population) per rolling window before rotating out-of-sample blocks.
5. **Non-Communicating Island Isolation:** Separating **Explorer** (frontier LLM novel AST hypotheses), **Connector** (frontier LLM cross-niche crossover), and **Exploiter** (`CMA-MAE` continuous refinement) prevents frontier LLM consensus bias from collapsing population diversity.
6. **Three-Tier Data Firewall:** `Development / Evolution Split` -> `Purged CPCV & SPA Gate` -> `Untouched Holdout Vault (opened ONCE per candidate release)` -> `Live-Tick Shadow Paper Arena`.

---

## 3. PRISM-QD Hybrid Architecture: Complete 4-Loop Specification

```mermaid
flowchart TB
    subgraph L1["Loop 1: Offline Predictive World Model (Weekly / Monthly)"]
        direction LR
        D1["Delta-Fixed Kite Candles + L2 Tick.depth"] --> F1["Point-in-Time Stationary Features"]
        F1 --> M1["6-State HMM + LGBM Parkinson Vol"]
        F1 --> M2["OFI / Micro-Price Drift Estimator"]
        F1 --> M3["Cost-Adjusted Triple-Barrier + Calibrated ONNX Meta-Labeler"]
    end

    subgraph L2["Loop 2: Offline Walk-Forward QD Evolution (Nightly / Weekend)"]
        direction LR
        ARC["MAP-Elites / CMA-MAE Archive\n(24-36 Cells + CASH_ONLY Sentinel)"]
        LLM["Tier-1 Frontier LLM Workers\nExplorer (30%) + Connector (20%)"]
        CMA["CMA-MAE Exploiter (50%)\nBounded Continuous Genes"]
        SIM["Deterministic NSE Simulator\n(Apr-2026 Fees + L2 Sweep + Latency)"]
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

    subgraph L3["Loop 3: Live-Tick Shadow Paper Arena (09:15-15:30 IST)"]
        direction LR
        WS["Live Kite MODE_FULL WS\n-> MarketDataService.ingest_tick"] --> FE["Shared FeatureEngine + Frozen ONNX"]
        FE --> SH["K=16-32 Promoted Elites + CASH_ONLY\n(Isolated SimulatedBroker & Ledgers)"]
        T2["Tier-2 Async Control Plane\n(Jev 1.16 / Gemini Decision 2 -> Redis 180s TTL)"] -. "RegimeOverlay" .-> SH
        SH --> FID["Drift & Calibration Monitor\n(Slippage Ratio phi_slip + ECE/Brier)"]
    end

    subgraph L4["Loop 4: Capital-Preserving Live Execution & Fast Demotion"]
        direction LR
        GATE["4-Lock Promotion Proof Gate\n(>=15-20 Sessions, >=50 Trades, 2+ Regimes)"] --> CAN["Canary Ramp: 10% -> 25% -> 50% -> 100%"]
        CAN --> GOV["Non-Bypassable 10-Layer RiskGovernor\n(95% CPPI, -1% Daily, -3%/-5% DD, +0.5R BE, 15:15 Flatten)"]
        GOV --> KITE["KiteLiveBroker (<=5 OPS, market_protection)"]
        KITE --> DEM["Fast Demotion Watch\n(Page-Hinkley / CUSUM + Slippage >1.5x)"]
    end

    M1 -- "Frozen ONNX (<1-3 ms)" --> SIM
    M2 -- "Frozen ONNX (<1-3 ms)" --> SIM
    M3 -- "Frozen ONNX (<1-3 ms)" --> SIM
    M1 -- "Frozen ONNX (<1-3 ms)" --> FE
    M2 -- "Frozen ONNX (<1-3 ms)" --> FE
    M3 -- "Frozen ONNX (<1-3 ms)" --> FE
    ARC -- "Top K=16-32 Elites" --> SH
    FID -- ">=15-20d Shadow Proof" --> GATE
    DEM -- "Auto-Demote to Shadow/CASH\n+ EOD Post-Mortem Trace" --> LLM
```

### 3.1 Loop Mechanics & Operational Cadence

1. **Loop 1 — Offline Predictive World-Model Training (Weekly / Monthly):**
   - Builds strictly point-in-time stationary features from Postgres `candles_1m`/`5m`/`15m` and recorded `Tick.depth` snapshots (using per-tick delta volume).
   - Fits the **6-state HMM + LightGBM Parkinson volatility forecaster** and **OFI/micro-price short-horizon drift model**.
   - Generates **Cost-Adjusted Triple-Barrier labels** ($u_t \ge 3.0\,c_{\text{RT}}$) with sample uniqueness weights and trains the **Meta-Labeler** (regularized LightGBM exported to **ONNX**, `<1–3 ms` inference) via Purged & Embargoed K-Fold CV + **Isotonic/Platt calibration** so $q_t$ matches empirical net win probability.
2. **Loop 2 — Offline Walk-Forward QD Evolution (Nightly / Weekend):**
   - Maintains a `24–36` cell MAP-Elites / CMA-MAE archive: `6 Regimes × 2 Horizons (MIS Intraday / CNC Swing) × 2–3 Turnover/Risk Profiles` (label-free coordinates). Every cell permanently stores a hard-coded **`CASH_ONLY` sentinel**; if no evolved genome statistically outperforms cash in that regime, the cell routes to `CASH`.
   - Nightly evaluation budget (`100–200` candidates): `30%` Frontier-LLM **Explorer** (reads structured JSON post-mortems of *losing* shadow/demoted trades and empty archive niches to synthesize new AST/config hypotheses), `20%` Frontier-LLM **Connector** (crosses over uncorrelated elites), and `50%` **CMA-MAE Exploiter** (refines bounded continuous risk/threshold genes).
   - Every candidate is evaluated in the deterministic NSE simulator (`SimulatedBroker` with exact 2026 Zerodha fees, L2 5-level sweep, and latency injection), logged to the cumulative Postgres trial ledger, and gated by the **7-Stage Validation Firewall** (Section 4).
3. **Loop 3 — Live-Tick Shadow Paper Arena (Continuous Intraday `09:15–15:30 IST`):**
   - Live Kite `MODE_FULL` ticks flow once through [`MarketDataService.ingest_tick`](../app/service.py#L22-L25) -> shared `FeatureEngine` -> frozen Loop-1 ONNX models, fanning out immutable read-only snapshots to `K = 16–32` validated shadow elites + `CASH_ONLY` in parallel isolated ledgers (zero duplicate market-data overhead; scales in `~1–4 ms/tick` up to 500 bots in Arena Mode).
   - Asynchronous Tier-2 worker (see [`./03-multi-model-architecture.md`](./03-multi-model-architecture.md)) updates Redis `RegimeOverlay` (`180s` TTL -> `FAIL_SAFE_HOLD`).
   - Tracks real-time **Execution Fidelity Ratio** $\phi_{\text{slip}} = \frac{\text{Shadow Realized Slippage}}{\text{Backtest Modeled Slippage}}$ and **Meta-Labeler Calibration Error (ECE / Brier score)**.
4. **Loop 4 — Capital-Preserving Live Allocation, Promotion & Fast Demotion:**
   - **Promotion Proof Gate (Shadow -> Live Canary):** Candidate must satisfy ALL checks: (a) passed 7-stage offline validation under `1.5×–2.0×` cost stress, (b) `>= 15–20` live NSE shadow sessions AND `>= 50` completed shadow round-trips across `>= 2` distinct volatility regimes, (c) positive net shadow expectancy with OOS shadow Sharpe `>= 0.8` (or bootstrap `p < 0.05` lower CI `> 0`), (d) shadow MDD `<= 50%` of live halt limit (`<= 2.5%`), (e) $\phi_{\text{slip}} \le 1.35\times$, (f) `0` hard `RiskGovernor` breaches, and (g) 4-lock operator/env unlock (`LIVE_TRADING_ENABLED=true`, `LIVE_CAPITAL_CAP_INR`, Redis `LIVE_UNLOCK_TOKEN`, `mode="live"`).
   - **Canary Capital Ramp & Regime Allocation:** Starts at **`10%`** of allocated sleeve (max `₹25k`) -> **`25%`** -> **`50%`** -> **`100%`** only after `5+` profitable sessions / `20+` profitable live trades per stage. Active capital across promoted elites is weighted by $\mathbf{p}_{\text{reg},t} \times \text{inverse-vol} \times \text{discounted Sortino}$, hard-bounded by the **`95%` ratcheting CPPI floor** (`0.97 × HWM` lock) and the **10-layer `RiskGovernor`** ([`./05-risk-engine-capital-preservation.md`](./05-risk-engine-capital-preservation.md)).
   - **Deterministic Fast Demotion:** Immediate auto-demotion to Shadow / `CASH` if:
     1. **One-Sided CUSUM / Page-Hinkley** detects negative drift in net per-trade expectancy: $g_t = \max(0, g_{t-1} + (\mu_0 - R_t^{\text{net}} - \delta)) > h_{\text{alarm}}$.
     2. Live drawdown hits `-3.0%` (`0.5×` size degrade) or `-5.0%` (`HARD_HALT` + flatten + demote).
     3. Realized slippage exceeds `1.5×–2.0×` modeled budget over `10` consecutive trades, broker reconciliation diverges (`qty != 0` or `cash > ₹10`), or feed status leaves `FRESH`.
     4. Demoted bots are never auto-re-enabled; full telemetry feeds nightly Loop 2 post-mortem analysis.

### 3.2 End-to-End PRISM-QD Pseudocode

```python
# Target orchestration blueprint: app/evolution/prism_qd.py

def loop1_train_world_models(candles_df, depth_snapshots, cost_model) -> WorldModels:
    features = build_pit_stationary_features(candles_df, depth_snapshots, volume_mode="delta")
    regime_vol_model = train_hmm_lgbm_purged(features, n_states=6, target="parkinson_vol_30m")
    ofi_drift_model  = train_ridge_ofi_drift(features, horizon_sec=60)

    # Cost-adjusted Triple-Barrier labels >= 3.0x Zerodha RT cost + uniqueness weights
    tb_labels, sample_weights = triple_barrier_labels(
        prices=candles_df.close, vol=regime_vol_model.pred_vol,
        min_tp_bps=3.0 * cost_model.roundtrip_bps(product="MIS"), max_hold_bars=12,
    )
    meta_labeler = train_calibrated_lgbm_purged_cv(
        features, tb_labels, sample_weight=sample_weights, calibration="isotonic", n_splits=5, embargo_pct=0.02
    )
    return export_frozen_onnx(regime_vol_model, ofi_drift_model, meta_labeler)


def loop2_nightly_qd_evolution(archive: MapElitesArchive, world_models: WorldModels, ledger: TrialLedger):
    post_mortems = ledger.fetch_recent_shadow_failures(limit=25)
    candidates: list[StrategyGenome] = []
    candidates += llm_explorer.propose(archive.empty_or_weak_cells(), post_mortems, n=45, max_genes=10, max_ast_depth=3)
    candidates += llm_connector.crossover(archive.uncorrelated_elites(), n=30)
    candidates += cma_mae_exploiter.sample(archive.cells(), n=75)

    for genome in candidates:
        ledger.record_trial_start(genome)  # Zero hidden trials: logged BEFORE evaluation!
        if passes_hard_disqualification(genome) is False:
            ledger.record_result(genome, fitness=-math.inf, reason="HARD_GATE")
            continue

        # 7-Stage Anti-Overfitting Firewall under 1.0x & 1.5x/2.0x friction + +100ms latency
        report = run_7_stage_validation(
            genome=genome, world_models=world_models, sim=NSEEventDrivenSim,
            n_eff=ledger.estimate_effective_trials_onc(),
        )
        ledger.record_result(genome, report=report)
        if report.passed_all_7_stages:
            archive.try_insert_pareto(cell=genome.niche_target, genome=genome, score=report.gt_score)

    return archive.select_shadow_cohort(k=24, include_cash_sentinel=True)


def loop3_4_live_tick_and_control_step(tick: Tick, state_mgr, feature_eng, world_models, shadow_bots, live_runner, overlay):
    market_state = state_mgr.apply_tick(tick)
    features = feature_eng.update(tick, market_state)             # Shared ONCE across all bots (<1ms)
    regime_probs, pred_vol = world_models.infer_fast(features)    # Frozen ONNX (<1-3ms)

    # Loop 3: Fan-out to K=16-32 Shadow Paper Elites + CASH_ONLY
    for bot in shadow_bots:
        intents = bot.policy.on_event(tick, features, bot.portfolio.view(), overlay)
        bot.step_risk_and_sim_broker(intents, market_state, cost_stress=1.0)

    # Loop 4: Gated Live Execution (only if 4-lock Promotion Proof armed & session == CONTINUOUS_ACTIVE)
    if live_runner.is_armed():
        active_weights = allocate_cppi_regime_weights(live_runner.promoted_elites, regime_probs, live_runner.ledger)
        for bot, weight in active_weights.items():
            intents = bot.policy.on_event(tick, features, live_runner.ledger.view(), overlay)
            for intent in intents:
                q_t = world_models.meta_labeler.predict_proba(features, intent)
                if q_t < bot.genome.meta_prob_min:
                    continue  # Default to CASH
                decision = live_runner.risk_governor.evaluate(intent, q_t, market_state, live_runner.ledger)
                if decision.approved:
                    live_runner.kite_broker.submit(decision.order)
        live_runner.check_cusum_and_demote(alarm_h=4.0, max_slip_ratio=1.35)
```

---

## 4. Seven-Stage Anti-Overfitting & Statistical Validation Protocol

Every candidate `StrategyGenome` or Loop-1 predictor MUST sequentially clear **all 7 stages** below before admission to the Loop-3 Shadow Paper Arena. **Failing any single gate equals immediate hard rejection.**

| Stage | Method | Exact Criterion / Threshold | Primary Overfitting Failure Caught |
|---|---|---|---|
| **1** | **Purged & Embargoed K-Fold CV** | Purge `[t_i0, t_i1]` overlaps; embargo $h_{\text{emb}} = \max(\lceil 0.02T \rceil, L_{\text{feat}} + H_{\max})$ | Serial autocorrelation & label-span leakage in Loop-1 ML |
| **2** | **Combinatorial Purged CV (CPCV)** | $N=10, k=2 \implies 45$ splits, **`9` complete OOS paths**; median OOS Sharpe $\ge 1.0$, 10th-pct $> 0.25$, `0%` losing paths (`<=10%` swing) | Lucky single-path regime timing |
| **3** | **WFO + Untouched Holdout Vault** | Anchored/rolling `6–12m` IS -> `1–2m` OOS (`WFE >= 0.50`, `>= 70%` positive windows); Vault (`15–20%` locked tail) opened ONCE (`Sharpe >= 60%` CPCV med) | Subtle causal time-arrow / scaler leakage |
| **4** | **Deflated Sharpe Ratio (DSR)** | **Per-period** $\widehat{SR}$ (never annualized!), ONC clustered $N_{\text{eff}}$ across cumulative Postgres ledger; **`DSR >= 0.95`** (`< 0.85` instant reject) | Multiple-testing bias & non-normal fat tails/skew |
| **5** | **CSCV Probability of Backtest Overfitting** | $S=16$ blocks ($\binom{16}{8}=12{,}870$ splits) over $M \times T$ ledger matrix; **`PBO < 0.20`** (strict `< 0.15`), $\mathbb{P}(\text{OOS loss} \mid \text{IS winner}) < 0.15$ | Rank instability / IS-champion OOS decay |
| **6** | **Hansen SPA + Romano-Wolf + Permutation** | Politis-Romano stationary bootstrap ($B=2{,}000$) vs CASH/NIFTY: **`p_SPA < 0.05`**, Romano-Wolf StepM FWER control, `1,000×` circular-shift **`p_perm < 0.05`** | Data snooping & spurious timing coincidence |
| **7** | **1,000-Draw Monte Carlo Stress Suite** | `+100/250/500 ms` latency, `1.5×/2.0×` slippage, `10–15%` winning passive-fill dropout, `±10%/±20%` plateau (`>=80%` profitable), NSE tail-shock replay; $\text{Sharpe}_{2\times} > 0.4$, 95th-pct $\text{MDD} \le \text{MDD}_{\text{cap}}$ | Fragile parameter spikes, execution decay, tail insolvency |

### Exact Mathematical Specifications (Stages 1–7)

1. **Stage 1 — Purged & Embargoed K-Fold CV** *(López de Prado, 2018, Ch. 7)*:
   For any test fold $[t_{\text{test,start}}, t_{\text{test,end}}]$:
   - **Purging:** Remove training samples $i$ whose Triple-Barrier label interval overlaps the test span: $[t_{i,0}, t_{i,1}] \cap [t_{\text{test,start}}, t_{\text{test,end}}] \neq \emptyset$.
   - **Embargoing:** Remove training samples immediately following the test fold within $[t_{\text{test,end}}, t_{\text{test,end}} + h_{\text{emb}}]$, where $h_{\text{emb}} = \max(\lceil 0.02\,T \rceil,\; L_{\text{feature}} + H_{\max})$.

2. **Stage 2 — Combinatorial Purged Cross-Validation (CPCV)** *(López de Prado, 2018, Ch. 12)*:
   Partition $T$ into $N$ contiguous chronological blocks and select $k$ test blocks per split (applying Stage 1 purging & embargoing at every boundary):
   $$S(N, k) = \binom{N}{k}, \qquad \varphi(N, k) = \frac{k}{N}\binom{N}{k} = \binom{N-1}{k-1}$$
   With the canonical NSE configuration **`N = 10, k = 2`**, CPCV generates **`45` purged splits** assembling **`9` complete, non-overlapping OOS backtest paths** (or `N=12, k=2` -> `66` splits, `11` paths).

3. **Stage 3 — Anchored/Rolling WFO + Untouched Holdout Vault**:
   Compute **Walk-Forward Efficiency** over sequential expanding (`6–12m`) IS $\to$ (`1–2m`) OOS windows:
   $$\text{WFE} = \frac{\text{OOS Annualized Net Return}}{\text{IS Annualized Net Return}} \ge 0.50$$
   The **Untouched Holdout Vault** (most recent `15–20%` of historical data, ~`3–6` months) remains path-locked during evolution and is opened **strictly once** per candidate release cohort.

4. **Stage 4 — Deflated Sharpe Ratio (DSR)** *(Bailey & López de Prado, 2014)*:
   > **CRITICAL UNIT RULE:** $\widehat{SR}$ and $V$ MUST be computed on **per-period** returns (e.g., daily net returns over $T$ trading days), **never** annualized ($\times \sqrt{252}$), before applying Mertens' standard error!

   Given per-period $\widehat{SR}$, sample skewness $\hat{\gamma}_3$, and raw kurtosis $\hat{\gamma}_4$ (`3` for Gaussian):
   $$\widehat{\sigma}(\widehat{SR}) = \sqrt{\frac{1 - \hat{\gamma}_3\,\widehat{SR} + \frac{\hat{\gamma}_4 - 1}{4}\widehat{SR}^2}{T - 1}}$$
   Using the **entire** cumulative Postgres trial ledger clustered via Optimal Number of Clusters (ONC) to yield $N_{\text{eff}}$ effective independent trials, cross-trial Sharpe variance $V = \text{Var}(\{\widehat{SR}_m\}_{m=1}^M)$, and Euler-Mascheroni constant $\gamma_{\text{EM}} \approx 0.5772$:
   $$SR_0^* = \sqrt{V}\left[(1 - \gamma_{\text{EM}})\,\Phi^{-1}\!\left(1 - \frac{1}{N_{\text{eff}}}\right) + \gamma_{\text{EM}}\,\Phi^{-1}\!\left(1 - \frac{1}{N_{\text{eff}}\,e}\right)\right]$$
   $$\text{DSR} = \Phi\!\left(\frac{\widehat{SR} - SR_0^*}{\widehat{\sigma}(\widehat{SR})}\right) \ge 0.95$$

5. **Stage 5 — Probability of Backtest Overfitting (PBO via CSCV)** *(Bailey, Borwein, López de Prado & Zhu, 2017)*:
   Assemble the $M \times T$ matrix of daily net returns across *every* evolved configuration in the trial ledger (including failures). Partition $T$ into $S = 16$ equal blocks yielding $\binom{16}{8} = 12{,}870$ symmetric IS/OOS splits $c \in \mathcal{C}$:
   - Identify IS winner $n^* = \arg\max_{n \in \{1\dots M\}} SR_{\text{IS}}(n)$ and its OOS relative rank $\bar{\omega}_c = \frac{\text{rank}_{\text{OOS}}(n^*)}{M + 1} \in (0, 1)$.
   - Compute logit $\lambda_c = \ln\!\left(\frac{\bar{\omega}_c}{1 - \bar{\omega}_c}\right)$.
   - Gate: $\widehat{\text{PBO}} = \frac{1}{|\mathcal{C}|}\sum_{c \in \mathcal{C}} \mathbb{I}(\lambda_c \le 0) < 0.20$ (`< 0.15` strict production gate). Always pair PBO (rank stability) with DSR and SPA (magnitude/skill).

6. **Stage 6 — Hansen's SPA Test (2005), Romano-Wolf StepM (2005) & Decision Permutation**:
   Define excess daily net return $d_{k,t} = R_{k,t}^{\text{net}} - R_{\text{bench},t}$ (benchmark = `CASH 0%` or `NIFTY 50` / T-bill). Resample $B = 2{,}000$ joint paths across all $M$ strategies using **Politis-Romano (1994) Stationary Block Bootstrap** (preserving serial and cross-strategy correlation, expected block length $\approx T^{1/3}$):
   - **Why Hansen SPA beats White's Reality Check:** White's RC ($V_T = \max_k \sqrt{T}\bar{d}_k$) unstudentized recentering loses statistical power whenever weak/junk strategies are added to the archive. Hansen's SPA studentizes by HAC standard error $\hat{\omega}_k$ and applies consistent recentering:
     $$T_T^{\text{SPA}} = \max\!\left[0,\; \max_k \frac{\sqrt{T}\,\bar{d}_k}{\hat{\omega}_k}\right], \qquad \mu_k^c = \bar{d}_k \cdot \mathbb{I}\!\left(\frac{\sqrt{T}\,\bar{d}_k}{\hat{\omega}_k} \le -\sqrt{2\ln\ln T}\right)$$
   - Pair with **Romano-Wolf StepM** to control Family-Wise Error Rate across all selected archive elites, and **Circular-Shift Decision Permutation** (`1,000` random circular shifts of the position vector against actual prices, preserving holding time and turnover while breaking timing alignment; require $p_{\text{SPA}} < 0.05$ and $p_{\text{perm}} < 0.05$).

7. **Stage 7 — 1,000-Draw Monte Carlo Friction, Dropout & Parameter-Plateau Stress**:
   - **Latency Injection:** `+100 ms`, `+250 ms`, `+500 ms` execution delays (testing alpha decay under Kite REST tail jitter).
   - **Cost & Slippage Stress:** `1.5×` and `2.0×` spread + impact scaling + simulated STT/fee shocks.
   - **Passive Queue Adverse Selection:** Randomly drop `10%–15%` of winning passive limit fills (modeling FIFO non-fills when price touches and runs away, while keeping losing adverse fills).
   - **Parameter Plateau Jitter:** `500` simultaneous draws perturbing all continuous genes by `±10%` and `±20%` (`>= 80%` of `±10%` neighbors must remain net profitable).
   - **NSE Tail-Shock Replay:** Historical gap-down / high-VIX stress replays (e.g., June 4, 2024 election shock) validating zero-debt survival and stop behavior.

---

## 5. Phase 2+ Roadmap: Offline RL (IQL) & Semantic GRPO Alignment

PRISM-QD deliberately launches **Phase 1** without end-to-end RL entry networks so the system reaches verifiable, interpretable, sub-millisecond production reliability quickly:

- **Phase 1 (Launch Baseline):** Calibrated LightGBM/ONNX Meta-Labeler + 6-State HMM/Parkinson Vol + MAP-Elites / CMA-MAE + Tier-1 Frontier LLM offline mutators.
- **Phase 2 (`>= 50,000` Logged Shadow Arena Trades):** Introduce **Offline RL (Implicit Q-Learning — IQL)** trained strictly on logged Shadow Arena trajectories for **exit timing, trailing-stop tightening, and dynamic bet sizing** inside the `RiskGovernor` bounds—never unconstrained entry discovery.
- **Phase 2+ (Local Mumbai GPU SLM Specialization):** Introduce **GRPO / GSPO** with `Trade-R1` **Dynamic-Effect Semantic Reward** $\mathcal{G}(r, s)$ to fine-tune an open-weight `8B` decision/gating model (e.g., `NVIDIA Nemotron 3.5 Decision`, see [`./03-multi-model-architecture.md`](./03-multi-model-architecture.md)) on NSE corporate announcements and regime veto tasks, eliminating cloud latency and token fees while keeping hallucination below `0.2%`.

---

## References & Cross-Links

### Architecture Cross-References
- Market Microstructure, Kite Limits & 2026 Fee Proofs: [`./01-market-microstructure-kite-sebi.md`](./01-market-microstructure-kite-sebi.md)
- 3-Tier Multi-Model Architecture & `ModelRouter`: [`./03-multi-model-architecture.md`](./03-multi-model-architecture.md)
- Unified Harness & L2 NSE Simulator: [`./04-trading-harness-simulator.md`](./04-trading-harness-simulator.md)
- 10-Layer Zero-Debt `RiskGovernor`: [`./05-risk-engine-capital-preservation.md`](./05-risk-engine-capital-preservation.md)
- Codebase Audit & Implementation Roadmap: [`./06-codebase-audit-and-roadmap.md`](./06-codebase-audit-and-roadmap.md)

### Verified Scientific Literature
- **Microstructure & Financial ML:** Cont, Kukanov & Stoikov (2014), *The Price Impact of Order Book Events*, J. Financial Econometrics 12(1):47–88; Stoikov (2018), *The Micro-Price: A High-Frequency Estimator of Future Prices*, Quantitative Finance; López de Prado (2018), *Advances in Financial Machine Learning* (Wiley).
- **RL & Reward Shaping:** Moody & Saffell (1998, NeurIPS; 2001, IEEE TNN), *Learning to Trade via Direct Reinforcement*; Schulman et al. (2017), *PPO*; Haarnoja et al. (2018), *SAC*; Kumar et al. (2020), *CQL*; Kostrikov et al. (2022), *IQL*; *MetaTrader / Bilevel RL* (`arXiv:2505.12759`); *Decision Transformers vs CQL/IQL* (`arXiv:2511.16475`); *Trading-R1* (`arXiv:2509.11420`); *Alpha-R1* (`arXiv:2512.23515`); *Trade-R1* (`arXiv:2601.03948`, Jan 2026); *DeepSeekMath Meets Order Book: GRPO & GSPO* (`arXiv:2605.25527`, May 2026).
- **Quality-Diversity, Evolution & LLM Agents:** Hansen & Ostermeier (2001), *CMA-ES*; Mouret & Clune (2015), *MAP-Elites*; Fontaine & Nikolaidis (2023), *CMA-MAE* (`arXiv:2205.10752`); DeepMind *AlphaEvolve* (`arXiv:2506.13131`); Microsoft *R&D-Agent-Quant* (`arXiv:2505.15155`, NeurIPS 2025); *Optimal Execution MAP-Elites + PPO* (`arXiv:2601.22113`); *QuantaAlpha* (`arXiv:2602.07085`, 2026); *Toward Reliable Evaluation of LLM-Based Financial MAS* (`arXiv:2603.27539`, Mar 2026); Abdi et al. (ACL 2026 Short #18), *Evolutionary Strategies at Scale Lead to Catastrophic Forgetting*; Zhao & Sha *GoAnt* (`arXiv:2609.08719`, Sep 2026); *CMA-MAPPO* (`arXiv:2612.14101`).
- **Anti-Overfitting Statistics:** Politis & Romano (1994), *Stationary Bootstrap*; White (2000), *Reality Check*; Hansen (2005), *SPA Test*; Romano & Wolf (2005), *StepM*; Bailey & López de Prado (2014), *Deflated Sharpe Ratio*; Bailey, Borwein, López de Prado & Zhu (2017), *PBO / CSCV*.
