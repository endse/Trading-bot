# 03 — Multi-Model Architecture & `ModelRouter` (Conditional Future Expansion)

> **Document Suite**: [Documentation Hub](./README.md) · **Related**: [01 — Market Microstructure & SEBI](./01-market-microstructure-kite-sebi.md) · [02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md) · [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md) · [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md) · [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md) · [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md) · [09 — Database Schema & ADRs](./09-database-schema-and-adr.md) · [11 — Open-Source NSE Model Research](./11-open-source-nse-model-research.md)
>
> **Activation Gate (`ADR-001` / `ADR-008`) — ZERO LLM SPEND IN MVP (`₹0/month`)**: Under the locked **Gated Two-Stage Architecture**, **Stage 1 (OHLCV-First Deterministic MVP)** runs with **zero cloud or local LLM calls (`₹0/month`)**. This document defines the **Stage 2 Conditional Future Expansion** `ModelRouter` specification, activated **only** after the MVP proves positive out-of-sample net expectancy AND active capital satisfies the `<= 0.15%/month` spend cap (`>= ₹15L–₹25L+` active capital; see [08](./08-historical-data-licensing-and-tco.md#43-minimum-viable-capital-mvc--break-even-return-analysis)). All modules under `app/llm/` are deferred until Stage 2.

---

## 1. Executive Summary (`ADR-008` Conditional Expansion)

Attempting to query cloud LLMs—even low-latency discriminative models like `TypeSafe Jev 1.16.0`—on every live tick or at "hundreds of trades per minute" fails simultaneously across **physics, economics, regulation, cognition, and reproducibility**:

1. **Speed-of-Light Tail Latency:** From AWS Mumbai (`ap-south-1`), US-hosted cloud APIs incur `190–235 ms` network RTT alone; even fast cloud System-One endpoints yield **`370–470 ms` P50** and **`550–2,700 ms` P95** end-to-end latency, causing adverse selection on breakout/stop candles.
2. **Broker & SEBI Hard Caps:** Zerodha Kite Connect enforces **`10 OPS`**, **`400 orders/min`**, and **`5,000 orders/day`**, while SEBI's retail algo framework (enforced **1 April 2026**) makes `10 OPS` the exchange-registration threshold plus static IP whitelisting and `NSE/INSP/77559` undertaking compliance. Naive `300 trades/min` (`600` entry+exit orders/min) violates `400 orders/min` immediately and exhausts `5,000 orders/day` in `12.5 minutes`, while post-April 2026 MIS fees (`~12–18 bps` all-in RT) deplete capital within minutes.
3. **Token Economics:** Polling frontier or mid-tier cloud LLMs at `300 calls/min` burns **`₹32,673–₹1,45,67,969/month`** before brokerage or STT. Even the original `~₹4,050–₹4,450/month` continuous-polling budget violates our `< ₹2,000/month` MVP ceiling.
4. **System-One Cognitive Jaggedness & Pre-Training Lookahead:** TypeSafe explicitly documents that `Jev` is not a calculator, reads timestamps as raw strings, suffers context rot, and lacks negation/choice invariance—while LLM agent runs differing only by random seed diverge by `5.2%` return (`arXiv:2611.19530`), and frontier pre-training weights encode 2015–2026 NSE market outcomes (bypassing payload PIT checks).

**Conditional Stage 2 Solution — Event-Driven, Fail-Open 3-Tier Architecture:**
- **Tier 1 (Offline Slow Brain — Weekly / CUSUM-Drift Triggered Batch API):** Frontier reasoning models (`Claude Opus 5.5`, `Claude Fable 5.2`, `GPT-6.2 Sol`, `Gemini 4 Carbon`) analyze post-mortems and synthesize typed `StrategyGenome` DSL mutations via **50% off Batch API** (`~₹400–₹700/mo` lean weekly/triggered cadence; `~₹3,864/mo` if run nightly at full reference cadence). **Any LLM-proposed genome requires post-cutoff forward shadow validation** (`ADR-006`) so pre-training memorization cannot pass historical backtests alone.
- **Tier 2 (Event-Driven Async Supervisory Veto — Fail-Open):** Discriminative System-One models (`TypeSafe Jev 1.16.0`, `Google gemini-decision-2`, or local `NVIDIA Nemotron 3.5 Decision 8B`) with fast generative fallbacks (`Haiku 5.5`, `GPT-6 Luna`, `Gemini 3.5 Flash-Lite`, Cerebras/Groq) run **strictly event-driven** (`0–5` calls/day on actual NSE corporate-announcement/news arrivals or `vol_z > 2.5` shocks, NOT continuous `1m–15m` polling). They write `RegimeOverlay` records to Redis (`TTL = max(2.5 × trigger_interval, 180s)`) as **optional event vetoes** (`veto_active=True` forces `risk_scale = 0.0`). On expiry or cloud outage, Tier 3 **fails open to deterministic local quantitative Layer 3 guards** (`regime_conf >= 0.65`, `vol_z <= 3.0`, `spread <= 2.5× median`), ensuring cloud outages never halt local trading.
- **Tier 3 (In-Process Tick Execution Reflex — `<1 ms`, `₹0/tick`):** Compiled `StrategyGenome` AST + calibrated LightGBM/ONNX meta-labeler + non-bypassable 10-layer `RiskGovernor` execute inside [`MarketDataService.ingest_tick`](../app/service.py#L22-L25) at zero token cost (`O(1)` scaling with tick rate).

---

## 2. Verified Late-2026 Model Landscape (As of Dec 17, 2026)

Every model name evaluated during architecture design (`opus`, `mythos`, `sol`, `carbon`, `jev`) corresponds to a verified 2026 release, with two operational findings: **`Claude Mythos 5.2` is access-restricted** (requiring substitution with its public finance/coding sibling **`Claude Fable 5.2`**), and **`TypeSafe Jev 1.16.0` is a non-generative "System One" discriminative decision model**, not a generative chat LLM.

### 2.1 Frontier, System-One, Fast-Cloud & Local Model Catalog

| Tier | Model (Verified Dec 2026) | Provider & Category | Public API Pricing (In / Out per 1M tok) | Access, Speed & Trading-Bot Fit |
|---|---|---|---|---|
| **T1** | **`Claude Opus 5.5`** (`claude-opus-5-5`) | Anthropic — Frontier Reasoning (`1M` ctx, adaptive thinking) | `$4.00 / $20.00` (Cache read: `$0.20`; Fast 2.5×: `$8.00 / $40.00`; Batch: `50%` off) | **GA public API.** Primary Tier-1 offline post-mortem analyst, playbook author & `StrategyGenome` Explorer/Connector. |
| **T1** | **`Claude Mythos 5.2`** *(Nov 9, 2026)* | Anthropic — Restricted Cyber/Bio Frontier Model | `$8.00 / $40.00` *(verified orgs only)* | **ACCESS-RESTRICTED — NOT publicly usable for retail trading.** Use public sibling **`Claude Fable 5.2`** or `Opus 5.5`. |
| **T1** | **`Claude Fable 5.2`** (`claude-fable-5-2`, *Nov 9, 2026*) | Anthropic — Public Finance & Coding Frontier Sibling | `$8.00 / $40.00` *(Batch: `50%` off)* | **GA public API.** Same-day public sibling to `Mythos 5.2` explicitly positioned for complex **coding & finance** synthesis. |
| **T1** | **`GPT-6.2 Sol`** (`gpt-6.2-sol`, *Nov 17, 2026*) | OpenAI — Value-Flagship Reasoning (`~67–109 tok/s`) | `$2.00 / $10.00` (Cached in: `$0.10`; Batch: `50%` off) | **GA public API.** Primary cost-efficient Tier-1 workhorse for Stage 2 evolution. (`GPT-6.3 Astra`: `$8.00 / $40.00`, `$0.40` cache). |
| **T1** | **`Gemini 4 Carbon`** (`gemini-4-carbon`, *GA Nov 10, 2026*) | Google — Deep Hypothesis-Testing Reasoning (`1M` ctx) | `$4.00 / $20.00` (Paid tier; Batch/Deferred `50%` off; `+10%` non-global) | **GA paid Gemini API.** Strong multi-step market hypothesis critique. *(No explicit cache/Live API until Jan 12, 2027)*. Siblings: `Neon` (`$3.00/$15.00`), `Hydrogen` (`$1.50/$7.50`, `~310 tok/s`). |
| **T2a** | **`TypeSafe Jev 1.16.0`** (*LTSafe, Dec 16, 2026*) | TypeSafe AI — **System-One Discriminative Model** (`24-mo` LTS) | `$0.042 / $0.00` (**output FREE**; `50%` promo `$0.021` thru Dec 31, 2026) | **GA public API** (`api.typesafe.ai`, OpenRouter, Vercel AI Gateway). **Non-generative:** single-pass typed booleans (`noul`), choices (`<= 255`), or rubric scores + calibrated probabilities. |
| **T2a** | **`Google gemini-decision-2`** (*Dec 15, 2026*) | Google — Multimodal System-One Decision Model (`262K` ctx) | `$0.10 / $0.00` (**output FREE**) | **GA Gemini Decisions API.** Up to `1,000` batched questions/req, `120–170 ms` US E2E, AA Decision Index **`78.6`** (vs `Jev 1.14` / `GLiDE v1.3` at `79.1`). |
| **T2a** | *Other Dec 2026 System-One Peers* | `Fastino GLiDE v1.3`, `SubQ Snap 1.3`, `Baseten Bison-1` | Provider-specific | Verified peers: `GLiDE v1.3` (`79.1`, `~351 ms`), `Snap 1.3` (`76.9`, `~138 ms`), `Bison-1` (open weights, `75.9`). |
| **T2b** | **`Claude Haiku 5.5`** / **`GPT-6 Luna`** | Anthropic / OpenAI — Fast Cloud Gen-LLMs | `$0.10 / $0.50` (`Haiku` cache read: `$0.01`) | Structured JSON fallback when System-One endpoints trip circuit breakers; `5m–15m` event summaries. |
| **T2b** | **`Gemini 3.5 Flash-Lite`** | Google — Low-Latency Gen-LLM (`~350 tok/s`, `MINIMAL` think) | `$0.30 / $2.50` | Low-latency structured news/filing parser (`<= 150` JSON output tokens). |
| **T2b** | **Cerebras WSE / Groq LPU** | Cerebras (`gpt-oss-120b`, `Qwen 3.8 27B`) / Groq (`gpt-oss-20b`) | Cerebras `$0.35 / $0.75` (`120B`), `$0.99 / $1.49` (`27B`); Groq `$0.075 / $0.30` (`20B`) | Cerebras `~2,000 tok/s` (`350 ms` med / `1,100 ms` P95); Groq `~960–1,000 tok/s`. Fast async JSON fallback. |
| **T3a** | **`NVIDIA Nemotron 3.5 Decision 8B`** (*Dec 15, 2026*) | NVIDIA — **Open-Weight `8.49B` System-One** (`7.09 GB` NVFP4, `131K` ctx) | `$0.00 / $0.00` marginal (`~₹76,752/mo` `g6.xlarge` L4 GPU incl. GST) | AA Decision Index **`66`**. Self-hostable in `ap-south-1` ONLY if capital `>= ₹50L–₹1Cr+` justifies `₹76.8k/mo` GPU burn. |
| **T3a** | *Local Open-Weight SLMs* | `Qwen 3.5-4B`, `Qwen 3.8`, `Gemma 4` (`vLLM` / `SGLang` / `llama.cpp`) | `$0.00 / $0.00` marginal | Local Mumbai semantic veto & `ML-Stage 2` `GRPO` fine-tuning host. |
| **T3b** | **Compiled DSL + GBDT/ONNX** | `StrategyGenome` AST + `LightGBM`/`XGBoost`/`ONNX`/`Treelite` | `₹0 / tick` | **Primary live tick executor** inside [`MarketDataService`](../app/service.py#L13) (`0.01–1.5 ms`, `10,000+` evals/sec). |

> [!NOTE]
> **Honest Verification Scope:** Independent third-party P50/P95 latency benchmarks for `jev-1.16.0` (released Dec 16, 2026) and self-hosted `NVIDIA Nemotron 3.5 Decision` on consumer GPUs are not yet published. `Jev` latency figures below cite measured `jev-1.13`/`1.14` production traffic (`OrcaRouter`/`VentureBeat`), while local `8B` NVFP4 single-pass timings (`15–45 ms`) are engineering estimates from standard prefill latencies.

### 2.2 Locked Best-Fit Open-Source Local NSE Model Stack (Stage 2 `₹0/mo` Path)

Before incurring any Stage 2 cloud API spend (`ADR-008`), local open-source models execute at **`₹0/mo` marginal API cost** on the verified development workstation (`i7-13700HX` 16c/24t, `16 GB` RAM, **RTX 4050 6 GB VRAM**):

- **Primary Tier-3b Local ML (`PR-8a`, CPU):** **`LightGBM` + `Microsoft Qlib DoubleEnsemble` (`MIT`)** Meta-Labeler exported to **`ONNX`** (`< 1.5 ms` CPU inference, zero train/serve skew), trained directly on [`OHLCVFeatureEngine`](../app/harness/features.py) features and Cost-Adjusted Triple-Barrier labels (`>= 3.0×` post-April 2026 Zerodha RT fees) inside `CPCV(10, 2)`.
- **Optional Tier-2-Local Async GPU Augmentations (`PR-8b`, RTX 4050 6 GB, fail-open Redis TTL):**
  - **`NeoQuasar/Kronos-small`** (`24.7M`, **`MIT`**, `~< 0.4 GB` VRAM est.) / `Kronos-base` (`102.3M`, `~< 1.0 GB` FP16 est.) for async `5m`/`15m` bar-close volatility and return priors — kept **only** if ablation improves OOS net Sharpe under `1.5×` slippage (`DSR >= 0.95`, `PBO < 0.20`).
  - **Local Indian financial NLP filing veto** (`sapt3009/AI4Invest-Indian-FinBERT` for **personal R&D only** since it inherits `ProsusAI/finbert`'s **`CC-BY-NC-SA-4.0`** non-commercial license; commercial-clean path uses fine-tuned **`ModernBERT` (`Apache-2.0`)** / **`DeBERTa-v3` (`MIT`)**) writing `veto_active=True` strictly on intraday NSE/BSE filing drops and `08:30–09:00 IST` pre-market screening.
- **Rejected for Direct Execution:** Community pre-trained NSE directional checkpoints on Hugging Face (e.g., `Trade-Intelix/nse-swing-trading-lightgbm` at `37.8%` 3-class accuracy, `29.2%` `BUY` precision) are **rejected** for order generation due to 5-day swing vs `5m–30m` `MIS` horizon mismatch, missing April-2026 Zerodha fee/circuit modeling, undeclared licenses, and `ADR-006` pre-training lookahead bias.

Full catalog, license matrix, NSE corporate-announcement look-ahead trap, and `PR-8a`/`PR-8b` roadmap: [11 — Open-Source NSE Model Research](./11-open-source-nse-model-research.md).

---

## 3. System-One (`Jev`) Cognitive Limits ("Jaggedness List") & Mandatory Mitigations

TypeSafe explicitly documents (`docs.typesafe.ai` & OrcaRouter production audits) seven structural limitations of `Jev` that make feeding raw tick streams or numeric order books an unsafe anti-pattern:

1. **Not a Calculator:** Unreliable at counting items, comparing raw numeric magnitudes (e.g., `2685.40` vs `2684.90` spread bps), and interpolating continuous scores.
2. **Timestamps Parsed as Raw Text:** Treats ISO timestamps (`09:16:00+05:30` vs `15:06:00+05:30`) as opaque strings—cannot reliably compute elapsed duration or NSE session proximity.
3. **Context Rot:** Degrades rapidly when noisy arrays of recent ticks, multi-bar OHLCV tables, or portfolio ledgers are injected into state.
4. **Structural Non-Invariance:** Asking a boolean question $Q$ and its logical negation $\neg Q$ can produce probabilities summing to `1.19` (rather than `1.00`), and switching from `noul` (boolean) to `choice` shifts calibration.
5. **Prompt Injection Surface:** External NSE corporate filings or financial news headlines inside `state` can hijack unguarded `instruction` classification.
6. **Dynamic `40 req/sec` Rate Limit & US-Only Hosting:** `api.typesafe.ai` enforces dynamic `40 req/s` ceilings and remains **US-only until at least mid-January 2027** (when APAC/EU nodes roll out), imposing `190–235 ms` network RTT from AWS Mumbai (`ap-south-1`).
7. **Minor-Version Probability Drift:** TypeSafe (`1.14 -> 1.16`) and Google (`Decision 1 -> 2`) both note that calibrated probability distributions shift across minor versions.

### 3.1 Mandatory Engineering Mitigations in `Trading-bot`

- **Strict Python Pre-Bucketing (Zero Arithmetic in `DecisionRequest`):** All numbers, spread ratios, volatility percentiles, and IST timestamps are pre-computed in Python inside the Tier-2 worker and serialized as clean semantic categories (`"spread_state": "wide_3x_normal"`, `"vol_regime": "95th_percentile"`, `"session_window": "continuous_midday"`, `"news_headline": "<sanitized_text>"`).
- **Symbol Batching & Anonymization Across `settings.instruments`:** All `10` core instruments from [`app/config.py`](../app/config.py#L15-L28) (`RELIANCE`, `HDFCBANK`, `ICICIBANK`, `INFY`, `TCS`, `SBIN`, `ITC`, `LT`, `AXISBANK`, `BHARTIARTL`) are anonymized (`SYM_01`..`SYM_10`) for external API compliance (see [08 — Data Licensing](./08-historical-data-licensing-and-tco.md#23-third-party-cloud-llm-data-transmission-policy-conditional-future-expansion-only)) and packed into **1 batched `DecisionRequest`** per trigger (`5–10` questions/symbol within `Jev`'s hard `<= 255` options limit).
- **Immutable Version Pinning + `threshold_profile_id`:** `ModelRouter` strictly pins **`jev-1.16.0`** (never `jev-latest`) and requires every Stage-2 `StrategyGenome` to bind a calibrated `threshold_profile_id` tested specifically against that pinned model version. **Critical Cross-Protocol Invariant:** Never feed uncalibrated fallback generative-LLM JSON scores into a `Jev`-calibrated `threshold_profile_id`; fallback providers may emit only binary/ordinal vetoes (`veto_active: bool`).
- **Untrusted Text Sandboxing:** External news/announcement headlines are stripped of control markers and wrapped in strict data-only delimiters inside `state` with explicit instruction precedence. *(Note: Live corporate-news/filing feeds are deferred to Stage 2 with a PIT-archived source so backtests and live execution share identical inputs.)*

---

## 4. AWS Mumbai (`ap-south-1`) Latency Matrix & Exact Cost Economics

### 4.1 End-to-End Execution Latency Matrix (AWS Mumbai -> NSE via Kite Connect)

Verified network & broker latency baselines:
- **Cloud RTT from AWS Mumbai (`ap-south-1`):** <-> Singapore (`ap-southeast-1`) **`~63 ms`**; <-> US East (`us-east-1`) **`~191–201 ms`**; <-> US West (`us-west-1/2`) **`~233–235 ms`**.
- **Zerodha Kite Connect Order RTT (`ap-south-1`):** **`45–55 ms`** normal market hours, spiking to **`80–120 ms`** on high-volatility / expiry candles (plus Kite WebSocket ~1 Hz snapshot broadcast relay variance of `~50–800 ms`).

| Execution Tier | Representative Engines | Mumbai Net RTT | TTFT / Prefill | Decode / Scoring | Kite Order RTT | **Total E2E Latency (P50 / P95)** | Viable Cadence |
|---|---|---|---|---|---|---|---|
| **Tier 1: Frontier Reasoning** | `Claude Opus 5.5` / `Fable 5.2`, `GPT-6.2 Sol` / `6.3 Astra`, `Gemini 4 Carbon` | `190–235 ms` | `2,000–45,000 ms` | `2,000–15,000 ms` | `55 ms` | **`5 s – 60 s+` (`P95: >90 s`)** | Offline weekly / CUSUM batch only |
| **Tier 2a: Cloud System-One** | `TypeSafe Jev 1.16.0` (US today), `Google gemini-decision-2` | `190–235 ms` *(`~65 ms` post-APAC)* | `123–175 ms` single-pass | `0 ms` (no text) | `55 ms` | **`370–470 ms` / `550–2,700 ms`** *(Jev 7d P95 spiked to `2,448 ms`)* | Async event-driven news/shock veto |
| **Tier 2b: Fast Cloud Gen-LLM** | Cerebras `gpt-oss-120b`, Groq `gpt-oss-20b`, `Flash-Lite`, `Haiku 5.5`, `GPT-6 Luna` | `65–235 ms` | `150–500 ms` | `80–450 ms` (`150` JSON tok) | `55 ms` | **`450–1,500 ms` / `1,200–3,000 ms`** | Async failover / JSON news parser |
| **Tier 3a: Mumbai GPU SLM** | Self-hosted `Nemotron 3.5 Decision 8B` NVFP4 / `Qwen 3.5-4B` (`ap-south-1`) | `<1 ms` (LAN) | `15–45 ms` *(est.)* | `0–15 ms` | `55 ms` | **`70–115 ms` / `150–200 ms`** | Sub-minute / fast event veto (`>= ₹50L+` AUM) |
| **Tier 3b: Compiled Policy + GBDT** | Deterministic `StrategyGenome` AST + `LightGBM`/`ONNX`/`Treelite` | **`0 ms`** | **`0.01–1.5 ms`** | **`0 ms`** | `55 ms` | **`55–60 ms` / `85–125 ms`** *(Kite RTT floor)* | **Every tick/bar (`10k+` evals/sec)** |

### 4.2 Exact Token Economics: Naive Per-Tick Polling vs. Lean Stage 2 Cadence

**Calculation Basis:** NSE continuous session = **`375 min/day`** (`09:15–15:30 IST`), **`21` trading days/month**, **`1 USD = ₹92.20`** (Dec 16, 2026 spot). Gen-LLM payload = `2,000` input tokens (`1,200` static cacheable + `800` dynamic state) + `150` JSON output tokens (Tier-1 assumes `1,500` thinking+output tokens; Mid-tier Gen-LLM reference assumes `400`). System-One payload = `1,000` input tokens + `$0.00` output.

| Model (Cloud API Inside Per-Tick Loop) | `100 calls/min` (`37,500/day`) Daily Cost *(Cached\*)* | `300 calls/min` (`112,500/day`) Daily Cost *(Cached\*)* | Monthly Cost `@ 300/min` (`21d`) | Monthly Drag on `₹5 Lakh` Capital (`@ 300/min`) |
|---|---|---|---|---|
| **`Claude Fable 5.2` / `GPT-6.3 Astra`** | `$2,508` / **`₹2,31,238`** | `$7,524` / **`₹6,93,713`** | **`₹1,45,67,969`** | Wipes capital in **`< 1 day`** |
| **`Gemini 4 Carbon`** *(no explicit cache until Jan 12, 2027)* | `$1,425` / **`₹1,31,385`** | `$4,275` / **`₹3,94,155`** | **`₹82,77,255`** | Wipes capital in **`1.3 days`** |
| **`Claude Opus 5.5`** | `$1,254` / **`₹1,15,619`** | `$3,762` / **`₹3,46,856`** | **`₹72,83,984`** | Wipes capital in **`1.4 days`** |
| **`GPT-6.2 Sol` / `Claude Sonnet 5.5`** | `$214.50` / **`₹19,777`** | `$643.50` / **`₹59,331`** | **`₹12,45,945`** | **`249% / month`** |
| **`Gemini 4 Hydrogen`** | `$182.81` / **`₹16,855`** | `$548.44` / **`₹50,566`** | **`₹10,61,885`** | **`212% / month`** |
| **Cerebras `Qwen 3.8 27B`** | `$82.63` / **`₹7,619`** | `$247.89` / **`₹22,856`** | **`₹4,79,972`** | **`96% / month`** |
| **Cerebras `gpt-oss-120b`** | `$30.47` / **`₹2,809`** | `$91.41` / **`₹8,428`** | **`₹1,76,981`** | **`35.4% / month`** |
| **`Gemini 3.5 Flash-Lite`** | `$24.41` / **`₹2,251`** | `$73.24` / **`₹6,752`** | **`₹1,41,802`** | **`28.4% / month`** |
| **`Claude Haiku 5.5` / `GPT-6 Luna`** | `$6.26` / **`₹577`** | `$18.79` / **`₹1,732`** | **`₹36,376`** | **`7.3% / month`** *(`36.4%` on `₹1L`)* |
| **Groq `gpt-oss-20b`** | `$5.62` / **`₹519`** | `$16.88` / **`₹1,556`** | **`₹32,673`** | **`6.5% / month`** *(`32.7%` on `₹1L`)* |
| **`Google gemini-decision-2`** *(1k in, `$0` out)* | `$3.75` / **`₹346`** | `$11.25` / **`₹1,037`** | **`₹21,782`** | **`4.4% / month`** *(`21.8%` on `₹1L`)* |
| **`TypeSafe Jev 1.16.0`** *(list `$0.042/M`)* | `$1.57` / **`₹145`** | `$4.72` / **`₹436`** | **`₹9,149`** | **`1.8% / month`** *(`9.1%` on `₹1L`)* |
| **MVP Core (Stage 1 — Locked)** | **`₹0`** | **`₹0`** | **`₹0 / mo`** | **`0.0% / mo`** *(Zero LLM calls; pure OHLCV + deterministic rules/LightGBM)* |
| **Stage 2 Lean (`ADR-008` Weekly Batch + Event Veto)** | **`~₹19–₹33 / day`** *(amortized)* | **`~₹19–₹33 / day`** *(`O(1)` w/ ticks)* | **`₹400–₹700 / mo`** | `0.03%–0.05%/mo` at `₹15L+` |
| **Stage 2 Full Reference (Nightly T1 + 5m T2)** | **`$2.09–$2.30` / `₹193–₹212`** | **`$2.09–$2.30` / `₹193–₹212`** *(`O(1)` w/ ticks)* | **`₹4,050–₹4,450 / mo`** | `0.16%–0.18%/mo` at `₹25L+` *(requires `GPT-6.2 Sol` `$2/$10` + Batch 50% off for nightly `50` genome proposals)* |

*\*Uncached Gen-LLM runs cost `15%–65%` more. **Itemized Derivation of Stage 2 Lean (`~₹400–₹700/mo`) vs. Full Reference (`~₹4,050–₹4,450/mo`)**: Stage 2 Lean runs `4` weekly Batch API sessions/month (`GPT-6.2 Sol` `$1/$5` Batch = `~25` batched Explorer/Connector calls of `15k` in / `3k` out = `~$0.75/week` = `~₹277/mo`) + `0–5` daily event-driven `Jev 1.16.0` / `Haiku 5.5` news vetoes (`~₹120–₹400/mo`). Full Reference assumes `10` daily Tier-1 calls on `Opus 5.5`/`GPT-6.2 Sol` (`~$1.99/day` ≈ `₹184/day`, routing bulk mutations to `GPT-6.2 Sol` `$2/$10` Batch rather than `Fable 5.2` `$8/$40` which would exceed the `₹250/day` cap) + `425` `Haiku 5.5` / `500` `Jev` calls (`~₹8–₹28/day`).*

### 4.3 Four Independent Proofs Why "Per-Tick Cloud LLM @ Hundreds of Trades/Min" Fails

1. **Speed-of-Light & Tail-Latency Adverse Selection:** Even non-generative cloud System-One models (`Jev 1.16.0` / `gemini-decision-2`) require `370–470 ms` P50 and up to `2,448–2,700 ms` P95 from Mumbai. During NSE open volatility (`09:15–09:45 IST`) or `14:30–15:15 IST` square-off flows, a `2.4 s` tail stall creates stale-quote fills and missed stop exits.
2. **Broker & SEBI Hard Caps + HFT Fee Ruin:** Zerodha Kite Connect enforces **`10 OPS`**, **`400 orders/min`**, and **`5,000 orders/day`** (SEBI also enforces `10 OPS` exchange registration + static IP whitelisting + `NSE/INSP/77559` undertaking). Placing `300 trades/min` (`600` entry+exit orders/min) violates `400 orders/min` immediately; even throttled to `400 orders/min`, `5,000 orders/day` is exhausted in **`12.5 minutes`**, locking out `96%` of the session—while post-April 2026 MIS round-trip costs (`~12–18 bps` @ `₹1L`) mathematically deplete capital at sub-minute cadence (`σ_1sec ≈ 0.6–1.3 bps` vs `~12–18 bps` hurdle).
3. **Jev Cognitive Jaggedness:** Directly feeding raw numerical L2 depth or Unix timestamps to `Jev` triggers its documented arithmetic, timestamp-parsing, context-rot, and non-invariance failure modes.
4. **Stochastic Non-Reproducibility & Pre-Training Leakage (`arXiv:2611.19530`, Nov 2026):** Uncached live LLM trading runs differing solely by random seed diverged by `5.2%` cumulative return, and frontier LLMs carry pre-2026 NSE market outcomes in weights—requiring strict post-cutoff forward validation.

---

## 5. The 3-Tier "Compile-Don't-Prompt" Architecture *(Stage 2 Conditional Expansion)*

```mermaid
flowchart TB
    subgraph T1["Tier 1: Offline Slow Brain (Weekly / CUSUM-Triggered Batch API)"]
        direction LR
        M1["Frontier Reasoning Models\nGPT-6.2 Sol | Opus 5.5 | Fable 5.2 | Gemini 4 Carbon\n(50% Batch API; Symbol-Anonymized)"]
        R1["Offline Roles:\n1. Daily/Weekly Regime Playbook\n2. Post-Mortem Analyst\n3. StrategyGenome DSL Mutator"]
        V1["7-Stage Statistical Gate + Post-Cutoff Shadow\n(NEVER deploys directly to Live)"]
        M1 --> R1 --> V1
    end

    subgraph T2["Tier 2: Async Event-Driven Supervisory Veto (Fail-Open)"]
        direction LR
        PRE["Python Pre-Bucketer\n(Zero arithmetic asked of Jev;\n10 anonymized symbols batched)"]
        M2A["System-One Decision Tier\nJev 1.16.0 | gemini-decision-2 | Local Nemotron 8B"]
        M2B["Fast Generative Failover\nHaiku 5.5 | GPT-6 Luna | Flash-Lite | Cerebras / Groq"]
        CB["Windowed Circuit Breaker & Spend Cap\n(>30% err/10 calls -> 60s open; <= ₹250/day)"]
        PRE --> M2A
        M2A -- "Failover" --> M2B
        M2A --> CB
        M2B --> CB
    end

    subgraph STORE["Shared Persistence & Hot State"]
        PG[("PostgreSQL (09 Schema Spec)\n- candles_1m/5m/15m\n- genomes & generation_lineage\n- llm_decisions (PIT replay tape)")]
        RD[("Redis Hot State\n- market:{symbol}\n- harness:overlay:{symbol} & harness:regime:latest (Fail-Open TTL)\n- harness:playbook:today")]
    end

    subgraph T3["Tier 3: Real-Time In-Process Tick Execution (<1 ms Local, ₹0/tick)"]
        direction LR
        FEED["KiteTicker MODE_FULL / Replay\n-> MarketDataService.ingest_tick()"]
        FEAT["Shared FeatureEngine + Frozen ONNX\n(OHLCV MVP; Tier-B L2 Future)"]
        COMP["Compiled StrategyGenome AST\n(Bounded <=10 genes, depth <=3)"]
        RISK["Non-Bypassable 10-Layer RiskGovernor\n(Two-Bucket / -1% Daily / -3%/-5% DD / +0.5R BE / 15:15 Flatten)"]
        EXEC["ExecutionBroker\n(SimulatedBroker | 4-Lock KiteLiveBroker <=5 OPS)"]
        FEED --> FEAT --> COMP --> RISK --> EXEC
    end

    V1 -- "Validated StrategyGenome JSON" --> PG
    PG -- "Load active cohort at startup" --> RD
    CB -- "Atomic RegimeOverlay Write (TTL >= 2.5x interval)" --> RD
    RD -- "0ms Sync (Expired -> Fail-Open to L3 Quant Guards)" --> COMP
    EXEC -- "Fills / Slippage / Risk Events" --> PG
    PG -- "EOD Trade Logs + Demotions" --> M1
```

### 5.1 Exact Tier Separation & Fail-Open Semantics

1. **Tier 1 (Offline Deep Reasoning — Weekly / CUSUM-Triggered Batch API):**
   - Consumes anonymized Postgres `roundtrip_trades`, `risk_events`, and NSE corporate calendars.
   - Outputs typed JSON artifacts: `DailyRegimePlaybook` (`harness:playbook:today`) and candidate `StrategyGenome` AST mutations.
   - **Hard Invariant:** Tier 1 NEVER places live orders and NEVER weakens `HardRiskLimits`. Every mutated genome must clear the 7-stage statistical firewall and post-cutoff Mode 3 shadow proof ([02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md)).
2. **Tier 2 (Async Event-Driven Supervisory Veto — Fail-Open):**
   - Executes on an **asynchronous background worker** triggered strictly by corporate-announcement/news events or extreme `vol_z > 2.5` anomalies.
   - Python pre-bucketing summarizes spread ratios, Parkinson volatility percentiles, IST session phase, and sanitized news into semantic categories, batching anonymized symbols into **1 API call** per trigger.
   - Writes atomic `RegimeOverlay` (`regime`, `long_veto`, `confidence`, `risk_scale ∈ [0.0, 1.0]`, `expires_at`) to Redis (`harness:regime:latest` / `harness:overlay:{symbol}`) with dynamic TTL **`TTL = max(2.5 × trigger_interval, 180s)`** (fixing the `180s` TTL vs `5m–15m` trigger self-DoS).
   - **Fail-Open on Timeout / Cloud Outage:** Tier 2 acts purely as an **optional veto** (`veto_active=True` -> `risk_scale=0.0`). If Tier 2 times out, trips its circuit breaker, or its Redis TTL expires, Tier 3 falls back cleanly to local deterministic Layer 3 quantitative guards (`regime_conf >= 0.65`, `vol_z <= 3.0`, `spread <= 2.5× median`), preventing third-party US outages from disabling local trading.
3. **Tier 3 (In-Process Tick Execution Reflex — `<1 ms`, `₹0/tick`):**
   - Runs directly behind [`MarketDataService.ingest_tick`](../app/service.py#L22-L25) -> [`MarketStateManager`](../app/state_manager.py#L10-L68) and delta-fixed [`CandleAggregator`](../app/candle_engine.py#L10-L89) with zero LLM dependencies on the tick thread.

---

## 6. Provider-Agnostic `ModelRouter` & Deterministic Reproducibility Contract

Before writing bespoke adapters under `app/llm/{schemas.py, providers/, cache.py, router.py}`, evaluate reusing **`litellm`** or **`pydantic-ai`** for standard OpenAI/Anthropic/Gemini transport, limiting custom adapter code strictly to `TypeSafeJevAdapter` and the PIT/SHA-256 replay cache.

### 6.1 Dual-Protocol Typed Interface & `DailyRegimePlaybook` Schema

```python
# Target module layout (Stage 2): app/llm/{schemas.py, providers/, cache.py, router.py}
from datetime import datetime
from enum import StrEnum
from typing import Any, Generic, Literal, Protocol, Sequence, TypeVar
from pydantic import BaseModel, Field, model_validator

T = TypeVar("T", bound=BaseModel)

class ModelTier(StrEnum):
    TIER1_REASONING = "tier1_reasoning"   # GPT-6.2 Sol / Opus 5.5 / Fable 5.2 / Gemini 4 Carbon
    TIER2_DECISION  = "tier2_decision"    # TypeSafe Jev 1.16.0 / gemini-decision-2 / local Nemotron 8B
    TIER2_FAST_LLM  = "tier2_fast_llm"    # Haiku 5.5 / GPT-6 Luna / Flash-Lite / Cerebras / Groq
    TIER3_LOCAL_SLM = "tier3_local_slm"   # Self-hosted Mumbai vLLM/SGLang (Nemotron 8B / Qwen 3.5-4B)

class BlackoutWindow(BaseModel, frozen=True):
    symbol: str | None = None             # None = market-wide blackout (e.g., RBI MPC)
    start_ist: str                        # "HH:MM:SS"
    end_ist: str
    reason: str

class DailyRegimePlaybook(BaseModel, frozen=True):
    trading_date_ist: str
    generated_at_utc: datetime
    model_id: str
    symbol_allowlist: tuple[str, ...]
    event_blackout_windows: tuple[BlackoutWindow, ...] = ()
    risk_budget_scalar: float = Field(default=1.0, ge=0.0, le=1.0)  # Can only tighten risk

class StructuredGenRequest(BaseModel, Generic[T]):
    tier: ModelTier
    as_of_ts: datetime                    # Point-in-Time (PIT) anti-leakage cutoff
    prompt_version: str
    static_system_prompt: str             # Prompt-cached prefix (cache_control / cached input)
    dynamic_context: dict[str, Any]       # Canonicalized, anonymized JSON payload
    output_schema_name: str               # Resolved via explicit schema registry (JSON-serializable)
    timeout_ms: int = 30000
    seed: int = 42

class DecisionQuestion(BaseModel):
    id: str
    kind: Literal["boolean", "choice", "rubric"]
    instruction: str
    options: list[str] | None = Field(default=None, max_length=255)  # Hard Jev <=255 guard

    @model_validator(mode="after")
    def _validate_options(self) -> "DecisionQuestion":
        if self.kind == "choice" and (not self.options or len(self.options) < 2):
            raise ValueError("choice questions require >= 2 options")
        if self.kind == "boolean" and self.options is not None:
            raise ValueError("boolean questions must not define options")
        return self

class DecisionRequest(BaseModel):
    tier: ModelTier = ModelTier.TIER2_DECISION
    as_of_ts: datetime                    # PIT cutoff timestamp
    threshold_profile_id: str             # Bound to pinned model_id calibration
    state: dict[str, Any]                 # Pre-bucketed anonymized semantic tokens ONLY
    questions: Sequence[DecisionQuestion] # Batched across anonymized instruments per call
    timeout_ms: int = 2000                # 2,000 ms avoids Mumbai->US P95 flapping (470-2,448 ms)

class DecisionAnswer(BaseModel):
    question_id: str
    value: bool | str | int
    probability: float                    # Calibrated P(value)
    confidence: float

class GenerativeProvider(Protocol):
    async def complete_structured(self, req: StructuredGenRequest[T], model_id: str) -> tuple[T, dict]: ...

class DecisionProvider(Protocol):
    async def decide(self, req: DecisionRequest, model_id: str) -> tuple[list[DecisionAnswer], dict]: ...
```

### 6.2 Provider Adapters & Cross-Protocol Failover

1. **`AnthropicAdapter`:** Supports `claude-opus-5-5`, `claude-fable-5-2`, and `claude-haiku-5-5` with `cache_control` prompt caching and `50%` Batch API for Stage 2 Tier-1 jobs.
2. **`GeminiAdapter`:** Uses the `google-genai` SDK for `gemini-4-carbon`, `gemini-4-hydrogen`, and `gemini-3.5-flash-lite`, plus Google's native Decisions API for `gemini-decision-2`.
3. **`OpenAICompatAdapter`:** Single shared `httpx`/OpenAI client covering `gpt-6.3-astra`, `gpt-6.2-sol`, `gpt-6-luna`, **Cerebras**, **Groq**, and self-hosted Mumbai **vLLM/SGLang** (`Nemotron 3.5 Decision` / `Qwen 3.5-4B`) via `base_url` configuration.
4. **`TypeSafeJevAdapter`:** Native `POST /v1/systemone` driver strictly pinned to **`jev-1.16.0`** (rejects unpinned aliases such as `jev-latest`).
5. **`DecisionToGenFallbackAdapter`:** Compiles a `DecisionRequest` into a strict binary/ordinal veto `StructuredGenRequest` targeting `Claude Haiku 5.5` or `GPT-6 Luna` if System-One endpoints trip circuit breakers—returning **veto booleans only** (never substituting uncalibrated probabilities into `Jev`-calibrated numeric thresholds).

### 6.3 Four Deterministic Record/Replay Modes, PIT Guard & Circuit Breakers

Every call hashes `(pinned_model_id | prompt_version | schema_hash | canonical_json(payload) | seed)` via `SHA-256` and logs to `llm_decisions` in Postgres:

| Harness Mode | Outbound HTTP? | Behavior & Purpose |
|---|---|---|
| **`LIVE_RECORD`** | Yes | Calls primary provider, persists immutable request/response, latency, token usage, and USD/INR cost to `llm_decisions`. |
| **`REPLAY_STRICT`** | **Never (`0` HTTP)** | Reads strictly from recorded `llm_decisions` cache by unique `cache_key`; raises **`ReplayMissError`** on miss for bit-exact backtests & CI runs. |
| **`MOCK_DETERMINISTIC`** | **Never (`0` HTTP)** | Fast seeded rule-based stub returning deterministic overlays/mutations for offline evolution at zero cost. |
| **`SHADOW_COMPARE`** | Yes (Async) | Calls primary (e.g., `jev-1.16.0`) and asynchronously mirrors to shadow candidates (`gemini-decision-2` / local `Nemotron`) to log Brier score & latency drift. |

**Three Non-Negotiable Router Safety Guards:**
1. **Point-in-Time (PIT) Anti-Leakage Guard:** Inspects every embedded candle, quote, or news timestamp inside `req.dynamic_context` / `req.state`; rejects the call immediately if any field timestamp `> req.as_of_ts`. Web search and grounding tools are **hard-disabled** in replay/backtest modes.
2. **Windowed Circuit Breakers & Fail-Open TTL (`max(2.5 × interval, 180s)`):** A sliding window trips open for `60s` if error rate exceeds **`> 30%` over the last `10` calls** (with `timeout_ms = 2000` so normal Mumbai-to-US P50/P95 latency does not flap the circuit) and cascades down the failover chain. If all failover routes fail or the Redis `RegimeOverlay` exceeds its TTL, Tier 3 defaults cleanly to **Fail-Open Local Quantitative Guards** (`Layer 3`: `regime_conf >= 0.65`, `vol_z <= 3.0`, `spread <= 2.5× median`) while protective stops and `15:15 IST` flattening stay active.
3. **Daily & Monthly Spend Governor:** Tracks cumulative real-time USD/INR expenditure against daily/monthly caps (`<= 0.15%/mo` of active capital for Stage 2; `₹0` in Stage 1 MVP). Exceeding budget gracefully pauses Tier-1/Tier-2 calls without ever interrupting Tier-3 exits or risk protection.

```mermaid
sequenceDiagram
    participant T2 as Tier-2 Event-Driven Worker
    participant PIT as PIT Guard + SHA-256 Cache
    participant CB as ModelRouter Circuit Breaker
    participant JEV as TypeSafe Jev 1.16.0 / Fallback
    participant RD as Redis RegimeOverlay
    participant T3 as Tier-3 RiskGovernor & Policy

    T2->>PIT: DecisionRequest (anonymized 10 symbols, as_of_ts, 2000ms)
    PIT->>PIT: Verify all embedded timestamps <= as_of_ts
    alt Mode == REPLAY_STRICT
        PIT-->>T2: Deterministic cache hit (or raise ReplayMissError)
    else Mode == LIVE_RECORD
        PIT->>CB: Forward pinned request (jev-1.16.0)
        CB->>JEV: POST /v1/systemone (timeout 2000ms)
        alt Healthy response (< 2000ms)
            JEV-->>CB: Calibrated DecisionAnswers + INR/USD cost
            CB->>RD: SET harness:regime:latest EX max(2.5*interval, 180)
        else >30% errors over 10 calls -> Circuit Open (60s)
            CB->>JEV: Failover: gemini-decision-2 -> Haiku 5.5 veto-only
            alt All routes exhausted or TTL expired
                RD-->>T3: Key expired / missing -> Fail-Open to L3 Quant Guards
                T3->>T3: Run local conf/vol_z/spread checks + SL / 15:15 flatten
            end
        end
    end
```

---

## 7. Verified Sources & Cross-References

### Architecture Cross-References
- Kite Connect Limits, SEBI Compliance & HFT Fee Ruin Proofs: [01 — Market Microstructure & SEBI](./01-market-microstructure-kite-sebi.md)
- Forecasting, Validation & PRISM-QD Algorithm: [02 — Forecasting, Strategy-Training & Validation](./02-training-algorithm-prism-qd.md)
- Unified Harness & `SimulatedBroker` Specification: [04 — Trading Harness & Simulator](./04-trading-harness-simulator.md)
- 10-Layer Non-Bypassable `RiskGovernor`: [05 — Risk Engine & Capital Preservation](./05-risk-engine-capital-preservation.md)
- Codebase Audit & Phased Backlog: [06 — Codebase Audit & Backlog](./06-codebase-audit-and-roadmap.md)
- Operations Runbook: [07 — Operations Runbook](./07-operations-runbook.md)
- Historical Data, Licensing & Cost Feasibility: [08 — Historical Data, Licensing & TCO](./08-historical-data-licensing-and-tco.md)
- Database Schema & ADRs: [09 — Database Schema & ADRs](./09-database-schema-and-adr.md)
- Open-Source NSE Model Research & Local ML Stack: [11 — Open-Source NSE Model Research](./11-open-source-nse-model-research.md)

### Verified External Sources (Dec 2026)
- **Anthropic (`Opus 5.5`, `Fable 5.2`, `Mythos 5.2`, `Haiku 5.5`):** [Claude Opus 5.5 Pricing](https://www.anthropic.com/claude/opus) | [Fable 5.2 & Mythos 5.2](https://www.anthropic.com/claude-fable-and-mythos-5-2) | [Claude Platform Pricing](https://platform.claude.com/docs/en/about-claude/pricing) | [Mythos Restricted Access](https://www.anthropic.com/claude/mythos)
- **OpenAI (`GPT-6.3 Astra`, `GPT-6.2 Sol`, `GPT-6 Luna`):** [OpenAI API Pricing](https://developers.openai.com/api/docs/pricing) | [OpenAI Models](https://developers.openai.com/api/docs/models) | [Introducing GPT-6.2 Astra & Sol](https://openai.com/index/introducing-gpt-6-2-astra-sol/)
- **Google (`Gemini 4 Carbon/Neon/Hydrogen`, `3.5 Flash-Lite`, `gemini-decision-2`):** [Gemini API Latest Models](https://aistudio.google.com/docs/latest-model) | [Gemini 4 Overview](https://innfactory.ai/en/ai-models/google-gemini/) | [Gemini Decision 2 Benchmarks](https://www.marktechpost.com/2026/12/16/best-ai-decision-models/)
- **System-One Decision Models (`Jev 1.16.0`, `Nemotron 3.5 Decision 8B`):** [TypeSafe Jev 1.16 LTSafe Release (Dec 16, 2026)](https://typesafe.ai/blog/jev-1-16) | [Jev Jaggedness & Latency Audit](https://www.orcarouter.ai/blog/jev-limitations) | [Jev Pricing Breakdown](https://www.rezolve.ai/blog/jev-pricing) | [NVIDIA Nemotron 3.5 Decision (Dec 15, 2026)](https://venturebeat.com/data/nvidia-says-nearly-1-5-of-ai-agent-decisions-are-simple-enough-to-hand-to-its-open-nemotron-3-5-decision)
- **Inference Speed, Latency, Broker & Regulatory Baselines:** [Cerebras Benchmarks](https://benchlm.ai/hosts/cerebras) | [Groq Benchmarks](https://benchlm.ai/hosts/groq) | [AWS Mumbai -> Singapore RTT](https://www.economize.cloud/resources/aws/latency/ap-south-1-vs-ap-southeast-1/) | [Inter-Region Latency Matrix](https://latency.bluegoat.net/) | [Kite Connect Rate Limits](https://kite.trade/docs/connect/v3/exceptions/) | [SEBI Retail Algo Circular `SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013`](https://www.sebi.gov.in/) | [USD/INR Dec 2026 Spot](https://www.mtfxgroup.com/tools/historical-currency-exchange-rates/usd-to-inr-rate/)
- **LLM Trading Reproducibility (2026):** [*LLM Trading Agents Earn Beta, Not Alpha* (`arXiv:2611.19530`)](https://arxiv.org/abs/2611.19530) | [*Execution Realism & Reproducibility* (`arXiv:2606.08285`)](https://arxiv.org/html/2606.08285v2) | [*DSL-Driven LLM Trading Strategies* (OpenReview)](https://openreview.net/pdf?id=RtjR6eZsgc)
