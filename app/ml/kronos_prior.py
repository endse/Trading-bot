from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Mapping, Protocol, Sequence

import numpy as np

from app.harness.events import DecimalCandle
from app.ml.overlays import BarClosePrior, compute_prior_ttl_seconds
from app.time_utils import ensure_utc

logger = logging.getLogger(__name__)

SUPPORTED_KRONOS_MODELS: tuple[str, ...] = (
    "NeoQuasar/Kronos-small",
    "NeoQuasar/Kronos-base",
)


@dataclass(frozen=True)
class KronosConfig:
    """Configuration for async ``NeoQuasar/Kronos`` (MIT) bar-close prior worker."""

    model_id: str = "NeoQuasar/Kronos-small"
    max_context_bars: int = 512
    pred_horizon_bars: int = 6
    device: Literal["auto", "cuda", "cpu"] = "auto"
    use_fp16: bool = True
    timeframe: str = "5m"
    bar_interval_seconds: int = 300

    def __post_init__(self) -> None:
        if self.max_context_bars < 16 or self.max_context_bars > 2048:
            raise ValueError(f"max_context_bars must be within [16, 2048], got {self.max_context_bars}")
        if self.pred_horizon_bars < 1:
            raise ValueError("pred_horizon_bars must be >= 1")
        if self.bar_interval_seconds < 1:
            raise ValueError("bar_interval_seconds must be >= 1")


class BarClosePriorProvider(Protocol):
    model_id: str

    def predict_batch(
        self,
        bars_by_symbol: Mapping[str, Sequence[DecimalCandle]],
        *,
        as_of_ts: datetime,
    ) -> dict[str, BarClosePrior]: ...


def _validate_causal_bars(
    symbol: str,
    bars: Sequence[DecimalCandle],
    *,
    as_of_utc: datetime,
    max_context_bars: int,
) -> list[DecimalCandle]:
    if not bars:
        return []
    for b in bars:
        if ensure_utc(b.ts) > as_of_utc:
            raise ValueError(
                f"PIT violation for {symbol}: bar ts {ensure_utc(b.ts).isoformat()} > as_of_ts {as_of_utc.isoformat()}"
            )
    ordered = sorted(bars, key=lambda item: ensure_utc(item.ts))
    return ordered[-max_context_bars:]


def _causal_parkinson_sigma_bps(bars: Sequence[DecimalCandle]) -> float:
    denom = 4.0 * math.log(2.0)
    sq_logs: list[float] = []
    for b in bars[-12:]:
        if b.high > 0 and b.low > 0 and b.high >= b.low:
            hl = math.log(float(b.high) / float(b.low))
            sq_logs.append(hl * hl)
    if not sq_logs:
        return 10.0
    sigma = math.sqrt(sum(sq_logs) / (denom * len(sq_logs)))
    return max(1.0, sigma * 10000.0)


class StubKronosPriorProvider:
    """Deterministic zero-GPU bar-close prior provider for CI and offline testing."""

    def __init__(self, config: KronosConfig | None = None) -> None:
        self.config = config or KronosConfig()
        self.model_id = f"stub:{self.config.model_id}"

    def predict_batch(
        self,
        bars_by_symbol: Mapping[str, Sequence[DecimalCandle]],
        *,
        as_of_ts: datetime,
    ) -> dict[str, BarClosePrior]:
        as_of_utc = ensure_utc(as_of_ts)
        ttl_sec = compute_prior_ttl_seconds(self.config.bar_interval_seconds)
        expires_at = as_of_utc + timedelta(seconds=ttl_sec)
        results: dict[str, BarClosePrior] = {}

        for raw_sym, raw_bars in bars_by_symbol.items():
            sym = raw_sym.strip().upper()
            window = _validate_causal_bars(
                sym,
                raw_bars,
                as_of_utc=as_of_utc,
                max_context_bars=self.config.max_context_bars,
            )
            if len(window) < 2:
                continue

            closes = np.array([float(b.close) for b in window], dtype=np.float64)
            rets = np.diff(np.log(np.maximum(closes, 1e-9)))
            recent = rets[-min(len(rets), self.config.pred_horizon_bars) :]
            drift_bps = float(np.mean(recent)) * self.config.pred_horizon_bars * 10000.0
            # Mild damping keeps stub prior well-calibrated and bounded
            expected_ret_bps = float(np.clip(drift_bps * 0.35, -150.0, 150.0))
            bar_sigma_bps = _causal_parkinson_sigma_bps(window)
            horizon_vol_bps = max(1.0, bar_sigma_bps * math.sqrt(self.config.pred_horizon_bars))

            z = expected_ret_bps / max(horizon_vol_bps, 1.0)
            prob_up = 1.0 / (1.0 + math.exp(-max(-8.0, min(8.0, z * 1.4))))
            prob_up = max(0.05, min(0.95, prob_up))

            results[sym] = BarClosePrior(
                symbol=sym,
                timeframe=self.config.timeframe,
                as_of_ts=as_of_utc,
                expected_ret_bps=expected_ret_bps,
                pred_vol_bps=horizon_vol_bps,
                direction_prob_up=prob_up,
                model_id=self.model_id,
                expires_at=expires_at,
            )
        return results


class KronosHFProvider:
    """Lazy-loaded ``NeoQuasar/Kronos`` Hugging Face / PyTorch GPU prior provider.

    Requires optional ``requirements-gpu.txt`` packages (``torch``, ``transformers``,
    ``safetensors``, ``huggingface-hub``). Raises an actionable ``RuntimeError`` when
    invoked on a CPU-only environment without those optional dependencies.
    """

    def __init__(self, config: KronosConfig | None = None) -> None:
        self.config = config or KronosConfig()
        self.model_id = self.config.model_id
        self._torch: Any = None
        self._model: Any = None
        self._tokenizer: Any = None
        self._device: str = "cpu"

    def _load_model(self) -> None:
        if self._model is not None:
            return
        try:
            import torch
            import transformers
        except ImportError as exc:
            raise RuntimeError(
                "KronosHFProvider requires optional GPU dependencies. "
                "Install them with: pip install -r requirements-gpu.txt"
            ) from exc

        self._torch = torch
        if self.config.device == "auto":
            self._device = "cuda" if torch.cuda.is_available() else "cpu"
        else:
            self._device = self.config.device

        dtype = torch.float16 if (self._device == "cuda" and self.config.use_fp16) else torch.float32
        self._tokenizer = transformers.AutoTokenizer.from_pretrained(self.config.model_id, trust_remote_code=True)
        self._model = transformers.AutoModelForCausalLM.from_pretrained(
            self.config.model_id,
            torch_dtype=dtype,
            trust_remote_code=True,
        )
        self._model.to(self._device)
        self._model.eval()
        logger.info("Loaded Kronos model=%s device=%s dtype=%s", self.config.model_id, self._device, dtype)

    def predict_batch(
        self,
        bars_by_symbol: Mapping[str, Sequence[DecimalCandle]],
        *,
        as_of_ts: datetime,
    ) -> dict[str, BarClosePrior]:
        as_of_utc = ensure_utc(as_of_ts)
        # Validate strict causality before touching GPU memory
        validated: dict[str, list[DecimalCandle]] = {}
        for raw_sym, raw_bars in bars_by_symbol.items():
            sym = raw_sym.strip().upper()
            window = _validate_causal_bars(
                sym,
                raw_bars,
                as_of_utc=as_of_utc,
                max_context_bars=self.config.max_context_bars,
            )
            if len(window) >= 2:
                validated[sym] = window
        if not validated:
            return {}

        self._load_model()
        torch = self._torch
        ttl_sec = compute_prior_ttl_seconds(self.config.bar_interval_seconds)
        expires_at = as_of_utc + timedelta(seconds=ttl_sec)
        results: dict[str, BarClosePrior] = {}

        with torch.no_grad():
            for sym, window in validated.items():
                closes = np.array([float(b.close) for b in window], dtype=np.float32)
                mean_c = float(np.mean(closes))
                std_c = max(float(np.std(closes)), 1e-6)
                norm = (closes - mean_c) / std_c
                # Encode normalized context for model forward pass
                payload = ",".join(f"{v:.3f}" for v in norm[-64:])
                inputs = self._tokenizer(payload, return_tensors="pt", truncation=True, max_length=512).to(self._device)
                outputs = self._model(**inputs)
                logits = outputs.logits[:, -1, :]
                score = float(torch.tanh(logits.mean()).item())

                bar_sigma_bps = _causal_parkinson_sigma_bps(window)
                horizon_vol_bps = max(1.0, bar_sigma_bps * math.sqrt(self.config.pred_horizon_bars))
                expected_ret_bps = float(np.clip(score * horizon_vol_bps * 0.5, -200.0, 200.0))
                prob_up = max(0.05, min(0.95, 1.0 / (1.0 + math.exp(-score * 1.5))))

                results[sym] = BarClosePrior(
                    symbol=sym,
                    timeframe=self.config.timeframe,
                    as_of_ts=as_of_utc,
                    expected_ret_bps=expected_ret_bps,
                    pred_vol_bps=horizon_vol_bps,
                    direction_prob_up=prob_up,
                    model_id=self.model_id,
                    expires_at=expires_at,
                )
        return results


__all__ = [
    "BarClosePriorProvider",
    "KronosConfig",
    "KronosHFProvider",
    "SUPPORTED_KRONOS_MODELS",
    "StubKronosPriorProvider",
]
