# Multi-Model Architecture & `ModelRouter` Specification

> **Scope & Status:** Target design blueprint for Decision **D4** (**3-Tier Compile-Don't-Prompt Architecture**) on NSE Cash Equities via Zerodha Kite Connect. All code paths under `app/llm/`, `app/harness/`, and `app/risk/` referenced in backticks represent target modules integrated with the existing Day 1 market-data pipeline in [`../app/service.py`](../app/service.py), [`../app/state_manager.py`](../app/state_manager.py), [`../app/candle_engine.py`](../app/candle_engine.py), and [`../app/config.py`](../app/config.py).

---

## Executive Summary (Decision D4)

Attempting to query cloud LLMs—even ultra-fast discriminative models like `TypeSafe Jev 1.16.0`—on every live tick or at "hundreds of trades per minute" fails simultaneously across **physics, economics, regulation, cognition, and reproducibility**:

1. **Speed-of-Light Tail Latency:** From AWS Mumbai (`ap-south-1`), US-hosted cloud APIs incur `190–235 ms` network RTT alone; even the fastest cloud System-One endpoints yield **`370–470 ms` P50** and **`550–2,700 ms` P95** end-to-end latency, causing severe adverse selection on breakout/stop candles.
2. **Broker & SEBI Hard Caps:** Zerodha Kite Connect enforces **`10 OPS`**, **`400 orders/min`**, and **`5,000 orders/day`**, while SEBI's retail algo framework (enforced **1 April 2026**) makes `10 OPS` the exchange-registration threshold plus mandatory static IP whitelisting and `NSE/INSP/77559` undertaking compliance. Naive `300 trades/min` (`600` entry+exit orders/min) violates `400 orders/min` immediately and exhausts `5,000 orders/day` in `12.5 minutes`, while post-April 2026 MIS fees (`~12–18 bps` all-in RT) wipe out capital in minutes.
3. **Token Economics:** Polling frontier or even mid-tier cloud LLMs at `300 calls/min` burns **`₹32,673–₹1,45,67,969/month`** before brokerage or STT.
4. **System-One Cognitive Jaggedness & LLM Non-Determinism:** TypeSafe explicitly documents that `Jev` is not a calculator, reads timestamps as raw strings, suffers context rot, and lacks negation/choice invariance—while LLM agent runs differing only by random seed diverge by `5.2%` return (`arXiv:2611.19530`).

**Our Solution — 3-Tier "Compile-Don't-Prompt-Per-Tick" Architecture:**
- **Tier 1 (Offline Slow Brain — Pre-Market `08:15` / Post-Market `15:45` / Weekend):** Frontier reasoning models (`Claude Opus 5.5`, `Claude Fable 5.2`, `GPT-6.2 Sol`, `Gemini 4 Carbon`) analyze post-mortems and synthesize typed `StrategyGenome` DSL mutations and `DailyRegimePlaybook` JSON (`~10` calls/day, `~₹184/day`).
- **Tier 2 (Intraday Supervisory Control Plane — `1m–15m` Bars & Async Events):** Discriminative System-One models (`TypeSafe Jev 1.16.0`, `Google gemini-decision-2`, or local `NVIDIA Nemotron 3.5 Decision 8B`) with fast generative fallbacks (`Haiku 5.5`, `GPT-6 Luna`, `Gemini 3.5 Flash-Lite`, Cerebras/Groq) run **asynchronously off the tick thread** on Python-bucketed semantic summaries, writing atomic `RegimeOverlay` records to Redis with a strict **`180s` TTL** (`FAIL_SAFE_HOLD` on expiry/timeout).
- **Tier 3 (In-Process Tick Execution Reflex — `<1 ms`, `₹0/tick`):** Compiled `StrategyGenome` AST + calibrated LightGBM/ONNX meta-labeler + non-bypassable 10-layer `RiskGovernor` execute right inside [`MarketDataService.ingest_tick`](../app/service.py#L22-L25) at zero token cost (`0.01–1.5 ms` compute + `~55 ms` Mumbai Kite order RTT), bringing total AI inference spend to **`~₹193–₹212/day` (`~₹4,050–₹4,450/month`)** regardless of tick rate (`O(1)` scaling!).

---

## 1. Verified Late-2026 Model Landscape (As of Dec 17, 2026)

Every model name evaluated during architecture design (`opus`, `mythos`, `sol`, `carbon`, `jev`) corresponds to a verified 2026 release, with two decisive operational findings: **`Claude Mythos 5.2` is access-restricted** (requiring substitution with its public finance/coding sibling **`Claude Fable 5.2`**), and **`TypeSafe Jev 1.16.0` is a non-generative "System One" discriminative decision model**, not a generative chat LLM.

### 1.1 Frontier, System-One, Fast-Cloud & Local Model Catalog

| Tier | Model (Verified Dec 2026) | Provider & Category | Public API Pricing (In / Out per 1M tok) | Access, Speed & Trading-Bot Fit |
|---|---|---|---|---|
| **T1** | **`Claude Opus 5.5`** (`claude-opus-5-5`) | Anthropic — Frontier Reasoning (`1M` ctx, adaptive thinking) | `$4.00 / $20.00` (Cache read: `$0.20`; Fast 2.5×: `$8.00 / $40.00`; Batch: `50%` off) | **GA public API.** Primary Tier-1 offline post-mortem analyst, playbook author & `StrategyGenome` Explorer/Connector. |
| **T1** | **`Claude Mythos 5.2`** *(Nov 9, 2026)* | Anthropic — Restricted Cyber/Bio Frontier Model | `$8.00 / $40.00` *(verified orgs only)* | **ACCESS-RESTRICTED — NOT publicly usable for retail trading.** Use public sibling **`Claude Fable 5.2`** or `Opus 5.5`. |
| **T1** | **`Claude Fable 5.2`** (`claude-fable-5-2`, *Nov 9, 2026*) | Anthropic — Public Finance & Coding Frontier Sibling | `$8.00 / $40.00` *(Batch: `50%` off)* | **GA public API.** Same-day public sibling to `Mythos 5.2` explicitly positioned for complex **coding & finance** synthesis. |
| **T1** | **`GPT-6.2 Sol`** (`gpt-6.2-sol`, *Nov 17, 2026*) | OpenAI — Value-Flagship Reasoning (`~67–109 tok/s`) | `$2.00 / $10.00` (Cached in: `$0.10`; Batch: `50%` off) | **GA public API.** Highest cost/intelligence Tier-1 workhorse for nightly evolution. (`GPT-6.3 Astra`: `$8.00 / $40.00`, `$0.40` cache). |
| **T1** | **`Gemini 4 Carbon`** (`gemini-4-carbon`, *GA Nov 10, 2026*) | Google — Deep Hypothesis-Testing Reasoning (`1M` ctx) | `$4.00 / $20.00` (Paid tier; Batch/Deferred `50%` off; `+10%` non-global) | **GA paid Gemini API.** Strong multi-step market hypothesis critique. *(No explicit cache/Live API until Jan 12, 2027)*. Siblings: `Neon` (`$3.00/$15.00`), `Hydrogen` (`$1.50/$7.50`, `~310 tok/s`). |
| **T2a** | **`TypeSafe Jev 1.16.0`** (*LTSafe, Dec 16, 2026*) | TypeSafe AI — **System-One Discriminative Model** (`24-mo` LTS) | `$0.042 / $0.00` (**output FREE**; `50%` promo `$0.021` thru Dec 31, 2026) | **GA public API** (`api.typesafe.ai`, OpenRouter, Vercel AI Gateway). **Non-generative:** single-pass typed booleans (`noul`), choices (`<= 255`), or rubric scores + calibrated probabilities. |
| **T2a** | **`Google gemini-decision-2`** (*Dec 15, 2026*) | Google — Multimodal System-One Decision Model (`262K` ctx) | `$0.10 / $0.00` (**output FREE**) | **GA Gemini Decisions API.** Up to `1,000` batched questions/req, `120–170 ms` US E2E, AA Decision Index **`78.6`** (vs `Jev 1.14` / `GLiDE v1.3` at `79.1`). |
| **T2a** | *Other Dec 2026 System-One Peers* | `Fastino GLiDE v1.3`, `SubQ Snap 1.3`, `Baseten Bison-1` | Provider-specific | Verified peers: `GLiDE v1.3` (`79.1`, `~351 ms`), `Snap 1.3` (`76.9`, `~138 ms`), `Bison-1` (open weights, `75.9`). |
| **T2b** | **`Claude Haiku 5.5`** / **`GPT-6 Luna`** | Anthropic / OpenAI — Fast Cloud Gen-LLMs | `$0.10 / $0.50` (`Haiku` cache read: `$0.01`) | Structured JSON fallback when System-One endpoints trip circuit breakers; `5m–15m` event summaries. |
| **T2b** | **`Gemini 3.5 Flash-Lite`** | Google — Ultra-Fast Gen-LLM (`~350 tok/s`, `MINIMAL` think) | `$0.30 / $2.50` | Low-latency structured news/filing parser (`<= 150` JSON output tokens). |
| **T2b** | **Cerebras WSE / Groq LPU** | Cerebras (`gpt-oss-120b`, `Qwen 3.8 27B`) / Groq (`gpt-oss-20b`) | Cerebras `$0.35 / $0.75` (`120B`), `$0.99 / $1.49` (`27B`); Groq `$0.075 / $0.30` (`20B`) | Cerebras `~2,000 tok/s` (`350 ms` med / `1,100 ms` P95); Groq `~960–1,000 tok/s`. Fast async JSON fallback. |
| **T3a** | **`NVIDIA Nemotron 3.5 Decision 8B`** (*Dec 15, 2026*) | NVIDIA — **Open-Weight `8.49B` System-One** (`7.09 GB` NVFP4, `131K` ctx) | `$0.00 / $0.00` marginal (self-hosted Mumbai GPU) | AA Decision Index **`66`**. Self-hostable on single `ap-south-1` L4 / RTX 4090 for `<1 ms` LAN RTT and zero token cost. |
| **T3a** | *Local Open-Weight SLMs* | `Qwen 3.5-4B`, `Qwen 3.8`, `Gemma 4` (`vLLM` / `SGLang` / `llama.cpp`) | `$0.00 / $0.00` marginal | Local Mumbai semantic veto & Phase 2+ `GRPO` fine-tuning host. |
| **T3b** | **Compiled DSL + GBDT/ONNX** | `StrategyGenome` AST + `LightGBM`/`XGBoost`/`ONNX`/`Treelite` | `₹0 / tick` | **Primary live tick executor** inside [`MarketDataService`](../app/service.py#L13) (`0.01–1.5 ms`, `10,000+` evals/sec). |

> [!NOTE]
> **Honest Verification Scope:** Independent third-party P50/P95 latency benchmarks for `jev-1.16.0` (released Dec 16, 2026) and self-hosted `NVIDIA Nemotron 3.5 Decision` on consumer GPUs are not yet published. `Jev` latency figures below cite measured `jev-1.13`/`1.14` production traffic (`OrcaRouter`/`VentureBeat`), while local `8B` NVFP4 single-pass timings (`15–45 ms`) are engineering estimates from standard prefill latencies.

---

## 2. System-One (`Jev`) Cognitive Limits ("Jaggedness List") & Mandatory Mitigations

TypeSafe explicitly documents (`docs.typesafe.ai` & OrcaRouter production audits) six structural limitations of `Jev` that make feeding raw tick streams or numeric order books a **fatal anti-pattern**:

1. **Not a Calculator:** Unreliable at counting items, comparing raw numeric magnitudes (e.g., `2685.40` vs `2684.90` spread bps), and interpolating continuous scores.
2. **Timestamps Parsed as Raw Text:** Treats ISO timestamps (`09:16:00+05:30` vs `15:06:00+05:30`) as opaque strings—cannot reliably compute elapsed duration or NSE session proximity.
3. **Context Rot:** Degrades rapidly when noisy arrays of recent ticks, multi-bar OHLCV tables, or portfolio ledgers are injected into state.
4. **Structural Non-Invariance:** Asking a boolean question $Q$ and its logical negation $\neg Q$ can produce probabilities summing to `1.19` (rather than `1.00`), and switching from `noul` (boolean) to `choice` shifts calibration.
5. **Prompt Injection Surface:** External NSE corporate filings or financial news headlines inside `state` can hijack unguarded `instruction` classification.
6. **Dynamic `40 req/sec` Rate Limit & US-Only Hosting:** `api.typesafe.ai` enforces dynamic `40 req/s` ceilings and remains **US-only until at least mid-January 2027** (when APAC/EU nodes roll out), imposing `190–235 ms` network RTT from AWS Mumbai (`ap-south-1`).
7. **Minor-Version Probability Drift:** TypeSafe (`1.14 -> 1.16`) and Google (`Decision 1 -> 2`) both note that calibrated probability distributions shift across minor versions.

### Mandatory Engineering Mitigations in `Trading-bot`

- **Strict Python Pre-Bucketing (Zero Arithmetic in `DecisionRequest`):** All numbers, spread ratios, volatility percentiles, and IST timestamps are pre-computed in Python inside the Tier-2 worker and serialized as clean semantic categories (`"spread_state": "wide_3x_normal"`, `"vol_regime": "95th_percentile"`, `"session_window": "continuous_midday"`, `"news_headline": "<sanitized_text>"`).
- **Symbol Batching Across `settings.instruments`:** All `10` core instruments from [`../app/config.py`](../app/config.py#L15-L28) (`RELIANCE`, `HDFCBANK`, `ICICIBANK`, `INFY`, `TCS`, `SBIN`, `ITC`, `LT`, `AXISBANK`, `BHARTIARTL`) are packed into **1 batched `DecisionRequest`** per trigger (`5–10` questions/symbol within `Jev`'s hard `<= 255` options limit), keeping calls under `<= 1` req/trigger rather than `10–50`.
- **Immutable Version Pinning + `threshold_profile_id`:** `ModelRouter` strictly pins **`jev-1.16.0`** (never `jev-latest`) and requires every `StrategyGenome` to bind a calibrated `threshold_profile_id` tested specifically against that pinned model version.
- **Untrusted Text Sandboxing:** External news/announcement headlines are stripped of control markers and wrapped in strict data-only delimiters inside `state` with explicit instruction precedence.

---

## 3. AWS Mumbai (`ap-south-1`) Latency Matrix & Exact Cost Economics

### 3.1 End-to-End Execution Latency Matrix (AWS Mumbai -> NSE via Kite Connect)

Verified network & broker latency baselines:
- **Cloud RTT from AWS Mumbai (`ap-south-1`):** <-> Singapore (`ap-southeast-1`) **`~63 ms`**; <-> US East (`us-east-1`) **`~191–201 ms`**; <-> US West (`us-west-1/2`) **`~233–235 ms`**.
- **Zerodha Kite Connect Order RTT (`ap-south-1`):** **`45–55 ms`** normal market hours, spiking to **`80–120 ms`** on high-volatility / expiry candles (plus Kite WebSocket ~1 Hz snapshot broadcast relay variance of `~50–800 ms`).

| Execution Tier | Representative Engines | Mumbai Net RTT | TTFT / Prefill | Decode / Scoring | Kite Order RTT | **Total E2E Latency (P50 / P95)** | Viable Cadence |
|---|---|---|---|---|---|---|---|
| **Tier 1: Frontier Reasoning** | `Claude Opus 5.5` / `Fable 5.2`, `GPT-6.2 Sol` / `6.3 Astra`, `Gemini 4 Carbon` | `190–235 ms` | `2,000–45,000 ms` | `2,000–15,000 ms` | `55 ms` | **`5 s – 60 s+` (`P95: >90 s`)** | Offline pre/post-market only |
| **Tier 2a: Fast Cloud Gen-LLM** | Cerebras `gpt-oss-120b`, Groq `gpt-oss-20b`, `Flash-Lite`, `Haiku 5.5`, `GPT-6 Luna` | `65–235 ms` | `150–500 ms` | `80–450 ms` (`150` JSON tok) | `55 ms` | **`450–1,500 ms` / `1,200–3,000 ms`** | `1m–15m` bars & async fallback |
| **Tier 2b: Cloud System-One** | `TypeSafe Jev 1.16.0` (US today), `Google gemini-decision-2` | `190–235 ms` *(`~65 ms` post-APAC)* | `123–175 ms` single-pass | `0 ms` (no text) | `55 ms` | **`370–470 ms` / `550–2,700 ms`** *(Jev 7d P95 spiked to `2,448 ms`)* | Async `5m–15m` regime & news gate |
| **Tier 3a: Mumbai GPU SLM** | Self-hosted `Nemotron 3.5 Decision 8B` NVFP4 / `Qwen 3.5-4B` (`ap-south-1`) | `<1 ms` (LAN) | `15–45 ms` *(est.)* | `0–15 ms` | `55 ms` | **`70–115 ms` / `150–200 ms`** | Sub-minute / fast event veto |
| **Tier 3b: Compiled Policy + GBDT** | Deterministic `StrategyGenome` AST + `LightGBM`/`ONNX`/`Treelite` | **`0 ms`** | **`0.01–1.5 ms`** | **`0 ms`** | `55 ms` | **`55–60 ms` / `85–125 ms`** *(Kite RTT floor)* | **Every tick (`10k+` evals/sec)** |

### 3.2 Exact Token Economics: Naive Per-Tick Cloud Polling vs. Compile-Don't-Prompt

**Calculation Basis:** NSE continuous session = **`375 min/day`** (`09:15–15:30 IST`), **`21` trading days/month**, **`1 USD = ₹92.20`** (Dec 16, 2026 spot). Gen-LLM payload = `2,000` input tokens (`1,200` static cacheable + `800` dynamic state) + `150` JSON output tokens (Tier-1 assumes `1,500` thinking+output tokens; Tier-1.5 assumes `400`). System-One payload = `1,000` input tokens + `$0.00` output.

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
| **RECOMMENDED: 3-Tier Compile-Don't-Prompt** *(`10` T1 + `425` T2-LLM + `500` Jev + `225k` T3 ticks)* | **`$2.09–$2.30` / `₹193–₹212`** | **`$2.09–$2.30` / `₹193–₹212`** *(`O(1)` w/ ticks!)* | **`₹4,050–₹4,450`** | **`0.85% / mo` on `₹5L`** *(`0.17%/mo` on `₹25L`)* |

*\*Uncached Gen-LLM runs cost `15%–65%` more. On `₹1 Lakh` retail capital, even `Haiku 5.5` or `Groq` at `300 calls/min` burns `33%–36%/month` before any Zerodha brokerage or STT.*

### 3.3 Four Independent Proofs Why "Per-Tick Cloud LLM @ Hundreds of Trades/Min" Fails

1. **Speed-of-Light & Tail-Latency Adverse Selection:** Even non-generative cloud System-One models (`Jev 1.16.0` / `gemini-decision-2`) require `370–470 ms` P50 and up to `2,448–2,700 ms` P95 from Mumbai. During NSE open volatility (`09:15–09:45 IST`) or `14:30–15:15 IST` square-off flows, a `2.4 s` tail stall guarantees stale-quote fills and missed stop exits.
2. **Broker & SEBI Hard Caps + HFT Fee Ruin:** Zerodha Kite Connect enforces **`10 OPS`**, **`400 orders/min`**, and **`5,000 orders/day`** (verified late-2026 ceilings; SEBI also enforces `10 OPS` exchange registration + static IP whitelisting + `NSE/INSP/77559` undertaking). Placing `300 trades/min` (`600` entry+exit orders/min) violates `400 orders/min` immediately; even throttled to `400 orders/min`, `5,000 orders/day` is exhausted in **`12.5 minutes`**, locking out `96%` of the session—while post-April 2026 MIS round-trip costs (`~12–18 bps` @ `₹1L`) mathematically destroy capital at sub-minute cadence (`σ_1sec ≈ 0.6–1.3 bps` vs `~12–18 bps` hurdle).
3. **Jev Cognitive Jaggedness:** Directly feeding raw numerical L2 depth or Unix timestamps to `Jev` triggers its documented arithmetic, timestamp-parsing, context-rot, and non-invariance failure modes.
4. **Stochastic Non-Reproducibility (`arXiv:2611.19530`, Nov 2026):** Uncached live LLM trading runs differing solely by random seed diverged by `5.2%` cumulative return—making direct per-tick LLM execution impossible to backtest, validate with `DSR`/`PBO`, or audit.

---

## 4. The 3-Tier "Compile-Don't-Prompt" Architecture

```mermaid
flowchart TB
    subgraph T1["Tier 1: Offline Slow Brain (08:15 Pre-Market / 15:45 Post-Market / Weekend)"]
        direction LR
        M1["Frontier Reasoning Models\nOpus 5.5 | Fable 5.2 | GPT-6.2 Sol | Gemini 4 Carbon\n(50% Batch API where async)"]
        R1["Offline Roles:\n1. Daily Regime Playbook Author\n2. Losing-Trade Post-Mortem Analyst\n3. StrategyGenome DSL Mutator"]
        V1["PRISM-QD 7-Stage Validation Gate\n(NEVER deploys directly to Live)"]
        M1 --> R1 --> V1
    end

    subgraph T2["Tier 2: Async Intraday Supervisory Control Plane (1m-15m & Event-Driven)"]
        direction LR
        PRE["Python Pre-Bucketer\n(Zero arithmetic asked of Jev;\n10 symbols batched per req)"]
        M2A["System-One Decision Tier\nJev 1.16.0 | gemini-decision-2 | Local Nemotron 3.5 Decision 8B"]
        M2B["Fast Generative Failover\nHaiku 5.5 | GPT-6 Luna | Flash-Lite | Cerebras / Groq"]
        CB["Circuit Breaker & Spend Cap\n(3 errors -> 60s open; ₹250/day)"]
        PRE --> M2A
        M2A -- "Failover" --> M2B
        M2A --> CB
        M2B --> CB
    end

    subgraph STORE["Shared Persistence & Hot State"]
        PG[("PostgreSQL (schema.sql)\n- candles_1m/5m/15m\n- genomes & generation_lineage\n- llm_decisions (PIT replay tape)")]
        RD[("Redis Hot State\n- market:{symbol}\n- overlay:{symbol} (180s TTL -> FAIL_SAFE_HOLD)\n- harness:regime:latest")]
    end

    subgraph T3["Tier 3: Real-Time In-Process Tick Execution (<1 ms Local, ₹0/tick)"]
        direction LR
        FEED["KiteTicker MODE_FULL / Replay\n-> MarketDataService.ingest_tick()"]
        FEAT["Shared FeatureEngine + Frozen ONNX\n(L2 OBI, Micro-Price, OFI, Vol, Meta-Prob)"]
        COMP["Compiled StrategyGenome AST\n(Bounded <=10 genes, depth <=3)"]
        RISK["Non-Bypassable 10-Layer RiskGovernor\n(95% CPPI, -1% Daily, -3%/-5% DD, +0.5R BE, 15:15 Flatten)"]
        EXEC["ExecutionBroker\n(SimulatedBroker | Gated KiteLiveBroker <=5 OPS)"]
        FEED --> FEAT --> COMP --> RISK --> EXEC
    end

    V1 -- "Validated StrategyGenome JSON" --> PG
    PG -- "Load active cohort at startup" --> RD
    CB -- "Atomic RegimeOverlay Write (TTL 180s)" --> RD
    RD -- "0ms In-Memory Sync (Expired -> risk_scale=0.0)" --> COMP
    EXEC -- "Fills / Slippage / Risk Events" --> PG
    PG -- "EOD Trade Logs + Demotions" --> M1
```

### Exact Tier Separation & Integration with `Trading-bot`

1. **Tier 1 (Offline Deep Reasoning — `~10` calls/day, `~₹184/day`):**
   - Consumes Postgres `candles_*`, completed `trades`, `risk_events`, and NSE corporate/macro calendars.
   - Outputs strictly typed JSON artifacts: `DailyRegimePlaybook` (symbol allowlist, blackout windows, scalar risk caps) and candidate `StrategyGenome` AST mutations.
   - **Hard Invariant:** Tier 1 NEVER places live orders and NEVER weakens `HardRiskLimits` (genomes can only tighten risk bounds). Every mutated genome must clear the 7-stage statistical firewall and Shadow Arena Proof Gate (see [`./02-training-algorithm-prism-qd.md`](./02-training-algorithm-prism-qd.md)).
2. **Tier 2 (Async Intraday Supervisory Control Plane — `~₹8–₹28/day`):**
   - Executes on an **asynchronous background worker** completely decoupled from the tick ingestion loop.
   - Python pre-bucketing summarizes L2 spread ratios, Parkinson volatility percentiles, IST session phase, and sanitized news into semantic tokens, batching all `10` symbols in `settings.instruments` ([`../app/config.py`](../app/config.py#L15-L28)) into **1 API call** per trigger.
   - Writes atomic `RegimeOverlay` (`regime`, `long_veto`, `short_veto`, `confidence`, `risk_scale ∈ [0.0, 1.0]`, `expires_at`) to Redis (`overlay:{symbol}` / `harness:regime:latest`) with a hard **`180s` TTL**.
   - **Timeout / Expiry Safety (`FAIL_SAFE_HOLD`):** If Tier 2 times out, trips its circuit breaker, or its `180s` Redis TTL expires, Tier 3 deterministically evaluates `risk_scale = 0.0` (`FAIL_SAFE_HOLD`)—blocking all new entries while continuing to execute protective stops, `+0.5R` breakeven locks, and `15:15 IST` MIS flattening unimpeded.
3. **Tier 3 (In-Process Tick Execution Reflex — `<1 ms`, `₹0/tick`):**
   - Integrates directly behind [`MarketDataService.ingest_tick`](../app/service.py#L22-L25) -> [`MarketStateManager`](../app/state_manager.py#L10-L68) and delta-fixed [`CandleAggregator`](../app/candle_engine.py#L10-L89).
   - Computes shared features ONCE per tick/bar, runs frozen Loop-1 ONNX models (`<1–3 ms`), evaluates compiled `StrategyGenome` ASTs (`<0.2 ms`, zero `eval()`/`exec()`), and routes every `OrderIntent` through the deterministic **10-layer `RiskGovernor`** (`95%` CPPI floor, `-1.0%` daily kill-switch, `-3%` / `-5%` drawdown halts, `+0.5R` breakeven lock, `>= 3.0×` RT cost edge gate, `15:15 IST` MIS flatten, client cap `<= 5 OPS` and `<= 15–25` daily trades; see [`./05-risk-engine-capital-preservation.md`](./05-risk-engine-capital-preservation.md)).
   - **Arena Synergy:** Running Tier 3 in pure compiled Python/NumPy/ONNX enables the **`50–500` bot Evolutionary Arena** to evaluate thousands of simulated days in seconds with zero LLM calls (`MOCK_DETERMINISTIC` or `REPLAY_STRICT`).

---

## 5. Provider-Agnostic `ModelRouter` & Deterministic Reproducibility Contract

Because generative LLMs (`Claude Opus 5.5`, `Claude Fable 5.2`, `GPT-6.2 Sol`, `Gemini 4 Carbon`, `Haiku 5.5`, `GPT-6 Luna`, Cerebras/Groq) and System-One discriminative models (`TypeSafe Jev 1.16.0`, `Google gemini-decision-2`, `NVIDIA Nemotron 3.5 Decision`) expose fundamentally different wire APIs, the target package `app/llm/{schemas.py, providers/, cache.py, router.py}` exposes **two typed Python `Protocol` contracts** behind one unified `ModelRouter`.

### 5.1 Dual-Protocol Typed Interface

```python
# Target module layout: app/llm/{schemas.py, providers/, cache.py, router.py}
from datetime import datetime
from typing import Generic, Literal, Protocol, Sequence, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T", bound=BaseModel)

class ModelTier(str):
    TIER1_REASONING = "tier1_reasoning"   # Opus 5.5 / Fable 5.2 / GPT-6.2 Sol / Gemini 4 Carbon
    TIER2_FAST_LLM  = "tier2_fast_llm"    # Haiku 5.5 / GPT-6 Luna / Flash-Lite / Cerebras / Groq
    TIER2_DECISION  = "tier2_decision"    # TypeSafe Jev 1.16.0 / gemini-decision-2 / local Nemotron 3.5 Decision
    TIER3_LOCAL_SLM = "tier3_local_slm"   # Self-hosted Mumbai vLLM/SGLang (Nemotron 8B / Qwen 3.5-4B)

class StructuredGenRequest(BaseModel, Generic[T]):
    tier: str
    as_of_ts: datetime                    # Point-in-Time (PIT) anti-leakage cutoff
    prompt_version: str
    static_system_prompt: str             # Prompt-cached prefix (cache_control / cached input)
    dynamic_context: dict                 # Canonicalized JSON payload
    output_schema: type[T]                # Strict Pydantic schema validation
    timeout_ms: int = 1500
    seed: int = 42

class DecisionQuestion(BaseModel):
    id: str
    kind: Literal["boolean", "choice", "rubric"]
    instruction: str
    options: list[str] | None = Field(default=None, max_length=255)  # Hard Jev <=255 guard

class DecisionRequest(BaseModel):
    tier: str = ModelTier.TIER2_DECISION
    as_of_ts: datetime                    # PIT cutoff timestamp
    threshold_profile_id: str             # Bound to pinned model_id calibration
    state: dict                           # Pre-bucketed semantic tokens ONLY (NO raw tick arrays!)
    questions: Sequence[DecisionQuestion] # Batched across all 10 instruments per call
    timeout_ms: int = 600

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

### 5.2 Provider Adapters & Cross-Protocol Failover

1. **`AnthropicAdapter`:** Supports `claude-opus-5-5`, `claude-fable-5-2`, and `claude-haiku-5-5` with `cache_control` prompt caching and `50%` Batch API for overnight Tier-1 jobs.
2. **`GeminiAdapter`:** Uses the `google-genai` SDK for `gemini-4-carbon`, `gemini-4-hydrogen`, and `gemini-3.5-flash-lite`, plus Google's native Decisions API for `gemini-decision-2`.
3. **`OpenAICompatAdapter`:** Single shared `httpx`/OpenAI client covering `gpt-6.3-astra`, `gpt-6.2-sol`, `gpt-6-luna`, **Cerebras**, **Groq**, **OpenRouter**, and self-hosted Mumbai **vLLM/SGLang** (`Nemotron 3.5 Decision` / `Qwen 3.5-4B`) via `base_url` configuration.
4. **`TypeSafeJevAdapter`:** Native `POST /v1/systemone` (or OpenRouter `systemone`) driver strictly pinned to **`jev-1.16.0`** (rejects unpinned aliases such as `jev-latest`).
5. **`DecisionToGenFallbackAdapter`:** Automatically compiles any `DecisionRequest` into a strict JSON-schema `StructuredGenRequest` targeting `Claude Haiku 5.5`, `GPT-6 Luna`, or local `Nemotron` if all System-One endpoints (`Jev 1.16.0`, `gemini-decision-2`) trip their circuit breakers.

### 5.3 Four Deterministic Record/Replay Modes, PIT Guard & Circuit Breakers

Every call hashes `(pinned_model_id | prompt_version | schema_hash | canonical_json(payload) | seed)` via `SHA-256` and logs to `llm_decisions` in Postgres (and optional local SQLite replay packs):

| Harness Mode | Outbound HTTP? | Behavior & Purpose |
|---|---|---|
| **`LIVE_RECORD`** | Yes | Calls primary provider, persists immutable request/response, latency, token usage, and USD/INR cost to `llm_decisions`. |
| **`REPLAY_STRICT`** | **Never (`0` HTTP)** | Reads strictly from recorded `llm_decisions` cache by content hash; raises **`ReplayMissError`** on miss -> guarantees `100%` bit-exact backtests & CI runs. |
| **`MOCK_DETERMINISTIC`** | **Never (`0` HTTP)** | Fast seeded rule-based stub returning deterministic overlays/mutations for `50–500` bot Arena evolution at zero cost. |
| **`SHADOW_COMPARE`** | Yes (Async) | Calls primary (e.g., `jev-1.16.0`) and asynchronously mirrors to shadow candidates (`Nemotron 3.5 Decision` local / `gemini-decision-2`) to log Brier score & latency drift before switching production routes. |

**Three Non-Negotiable Router Safety Guards:**
1. **Point-in-Time (PIT) Anti-Leakage Guard:** Inspects every embedded candle, quote, or news timestamp inside `req.dynamic_context` / `req.state`; rejects the call immediately if any field timestamp `> req.as_of_ts`. Web search and grounding tools are **hard-disabled** in replay/backtest modes.
2. **Sliding-Window Circuit Breakers & `180s` TTL `FAIL_SAFE_HOLD`:** Three consecutive provider timeouts, `429`s, or `5xx`s trip the provider circuit open for `60s` and cascade down the failover chain (`Jev 1.16.0` -> `gemini-decision-2` -> local `Nemotron` -> `Haiku 5.5` / `GPT-6 Luna`). If all failover routes fail or the Redis `RegimeOverlay` exceeds its `180s` TTL, Tier 3 transitions automatically to **`FAIL_SAFE_HOLD` (`risk_scale = 0.0`)**, blocking new entries while keeping deterministic stops and `15:15 IST` flattening active.
3. **Daily Spend Governor:** Tracks cumulative real-time USD/INR expenditure per tier against a hard daily budget (default **`₹250/day`**). Exceeding budget gracefully pauses Tier-1 nightly evolution or Tier-2 non-critical calls without ever interrupting Tier-3 position exits or risk protection.

```mermaid
sequenceDiagram
    participant T2 as "Tier-2 Async Worker"
    participant PIT as "PIT Guard + SHA-256 Cache"
    participant CB as "ModelRouter Circuit Breaker"
    participant JEV as "TypeSafe Jev 1.16.0 / Fallback"
    participant RD as "Redis RegimeOverlay (180s TTL)"
    participant T3 as "Tier-3 RiskGovernor & Policy"

    T2->>PIT: DecisionRequest (pre-bucketed 10 symbols, as_of_ts)
    PIT->>PIT: Verify all embedded timestamps <= as_of_ts
    alt Mode == REPLAY_STRICT
        PIT-->>T2: Deterministic cache hit (or raise ReplayMissError)
    else Mode == LIVE_RECORD
        PIT->>CB: Forward pinned request (jev-1.16.0)
        CB->>JEV: POST /v1/systemone (timeout 600ms)
        alt Healthy response (< 600ms)
            JEV-->>CB: Calibrated DecisionAnswers + cost
            CB->>RD: SET overlay:{symbol} EX 180 (risk_scale in [0, 1])
        else 3 timeouts or 429s -> Circuit Open (60s)
            CB->>JEV: Failover: gemini-decision-2 -> local Nemotron -> Haiku 5.5
            alt All routes exhausted or TTL > 180s
                RD-->>T3: Key expired / missing -> FAIL_SAFE_HOLD (risk_scale = 0.0)
                T3->>T3: Block new entries, continue SL / +0.5R BE & 15:15 flatten
            end
        end
    end
```

---

## 6. Verified Sources & Cross-References

### Architecture Cross-References
- Kite Connect Limits, SEBI Compliance & HFT Fee Ruin Proofs: [`./01-market-microstructure-kite-sebi.md`](./01-market-microstructure-kite-sebi.md)
- PRISM-QD Training Algorithm & 7-Stage Validation: [`./02-training-algorithm-prism-qd.md`](./02-training-algorithm-prism-qd.md)
- Unified Harness & SimulatedBroker Specification: [`./04-trading-harness-simulator.md`](./04-trading-harness-simulator.md)
- 10-Layer Non-Bypassable `RiskGovernor`: [`./05-risk-engine-capital-preservation.md`](./05-risk-engine-capital-preservation.md)
- Codebase Audit & Phased Implementation Roadmap: [`./06-codebase-audit-and-roadmap.md`](./06-codebase-audit-and-roadmap.md)

### Verified External Sources (Dec 2026)
- **Anthropic (`Opus 5.5`, `Fable 5.2`, `Mythos 5.2`, `Haiku 5.5`):** [Claude Opus 5.5 Pricing](https://www.anthropic.com/claude/opus) | [Fable 5.2 & Mythos 5.2](https://www.anthropic.com/claude-fable-and-mythos-5-2) | [Claude Platform Pricing](https://platform.claude.com/docs/en/about-claude/pricing) | [Mythos Restricted Access](https://www.anthropic.com/claude/mythos)
- **OpenAI (`GPT-6.3 Astra`, `GPT-6.2 Sol`, `GPT-6 Luna`):** [OpenAI API Pricing](https://developers.openai.com/api/docs/pricing) | [OpenAI Models](https://developers.openai.com/api/docs/models) | [Introducing GPT-6.2 Astra & Sol](https://openai.com/index/introducing-gpt-6-2-astra-sol/)
- **Google (`Gemini 4 Carbon/Neon/Hydrogen`, `3.5 Flash-Lite`, `gemini-decision-2`):** [Gemini API Latest Models](https://aistudio.google.com/docs/latest-model) | [Gemini 4 Overview](https://innfactory.ai/en/ai-models/google-gemini/) | [Gemini Decision 2 Benchmarks](https://www.marktechpost.com/2026/12/16/best-ai-decision-models/)
- **System-One Decision Models (`Jev 1.16.0`, `Nemotron 3.5 Decision 8B`):** [TypeSafe Jev 1.16 LTSafe Release (Dec 16, 2026)](https://typesafe.ai/blog/jev-1-16) | [Jev Jaggedness & Latency Audit](https://www.orcarouter.ai/blog/jev-limitations) | [Jev Pricing Breakdown](https://www.rezolve.ai/blog/jev-pricing) | [NVIDIA Nemotron 3.5 Decision (Dec 15, 2026)](https://venturebeat.com/data/nvidia-says-nearly-1-5-of-ai-agent-decisions-are-simple-enough-to-hand-to-its-open-nemotron-3-5-decision)
- **Inference Speed, Latency, Broker & Regulatory Baselines:** [Cerebras Benchmarks](https://benchlm.ai/hosts/cerebras) | [Groq Benchmarks](https://benchlm.ai/hosts/groq) | [AWS Mumbai -> Singapore RTT](https://www.economize.cloud/resources/aws/latency/ap-south-1-vs-ap-southeast-1/) | [Inter-Region Latency Matrix](https://latency.bluegoat.net/) | [Kite Connect Rate Limits](https://kite.trade/docs/connect/v3/exceptions/) | [SEBI 10 OPS Retail Algo Framework](https://tradetron.tech/pages/sebi-algo-trading-rules) | [USD/INR Dec 2026 Spot](https://www.mtfxgroup.com/tools/historical-currency-exchange-rates/usd-to-inr-rate/)
- **LLM Trading Reproducibility (2026):** [*LLM Trading Agents Earn Beta, Not Alpha* (`arXiv:2611.19530`)](https://arxiv.org/abs/2611.19530) | [*Execution Realism & Reproducibility* (`arXiv:2606.08285`)](https://arxiv.org/html/2606.08285v2) | [*DSL-Driven LLM Trading Strategies* (OpenReview)](https://openreview.net/pdf?id=RtjR6eZsgc)
