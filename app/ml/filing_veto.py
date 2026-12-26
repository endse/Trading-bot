from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol, Sequence

from app.ml.overlays import FilingVetoOverlay, compute_filing_veto_ttl_seconds
from app.time_utils import ensure_utc

logger = logging.getLogger(__name__)

NON_COMMERCIAL_MODEL_IDS: frozenset[str] = frozenset(
    {
        "sapt3009/AI4Invest-Indian-FinBERT",
        "ProsusAI/finbert",
    }
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_PROMPT_DELIM_RE = re.compile(r"(<\|[^>]*\|>|```+|###\s*system|ignore\s+previous\s+instructions?)", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_TIME_PART_RE = re.compile(r"[T\s]\d{2}:\d{2}")

HARD_VETO_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("sebi order", "REGULATORY"),
    ("show cause", "REGULATORY"),
    ("auditor resign", "GOVERNANCE"),
    ("qualified opinion", "GOVERNANCE"),
    ("forensic audit", "GOVERNANCE"),
    ("insolvency", "SOLVENCY"),
    ("nclt", "SOLVENCY"),
    ("default on", "SOLVENCY"),
    ("credit downgrade", "CREDIT"),
    ("promoter pledge", "PLEDGE"),
    ("trading halt", "EXCHANGE_HALT"),
    ("fraud", "GOVERNANCE"),
    ("raids", "REGULATORY"),
    ("penalty", "REGULATORY"),
    ("tax demand", "REGULATORY"),
)

CAUTION_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("block deal", "FLOW_EVENT"),
    ("bulk deal", "FLOW_EVENT"),
    ("earnings miss", "EARNINGS"),
    ("loss widens", "EARNINGS"),
    ("guidance cut", "EARNINGS"),
    ("board meeting", "CORPORATE_ACTION"),
    ("quarterly results", "EARNINGS"),
    ("q1 results", "EARNINGS"),
    ("q2 results", "EARNINGS"),
    ("q3 results", "EARNINGS"),
    ("q4 results", "EARNINGS"),
)


def parse_strict_utc_timestamp(raw: str | datetime) -> datetime:
    """Parse a strict second-level timezone-aware timestamp into UTC.

    Explicitly rejects calendar-date-only strings (e.g. ``"2026-12-21"``) and naive
    datetimes so after-hours NSE/BSE filings can never leak into earlier bars.
    """
    if isinstance(raw, datetime):
        if raw.tzinfo is None:
            raise ValueError(f"Naive datetime rejected for corporate filing: {raw!r}")
        return raw.astimezone(timezone.utc)
    if not isinstance(raw, str):
        raise ValueError(f"Expected ISO timestamp string or datetime, got {type(raw).__name__}")
    text = raw.strip()
    if not text or not _TIME_PART_RE.search(text):
        raise ValueError(
            f"Calendar-date-only or missing-time timestamp rejected (PIT guard): {raw!r}"
        )
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"Timezone-naive filing timestamp rejected (PIT guard): {raw!r}")
    return dt.astimezone(timezone.utc)


def sanitize_filing_text(text: str, *, max_chars: int = 240) -> str:
    """Strip HTML tags, control chars, and prompt-injection delimiters."""
    cleaned = _HTML_TAG_RE.sub(" ", text or "")
    cleaned = _PROMPT_DELIM_RE.sub(" ", cleaned)
    cleaned = _CTRL_CHAR_RE.sub(" ", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned[:max_chars]


@dataclass(frozen=True)
class CorporateFiling:
    """Point-in-time NSE/BSE corporate filing with untrusted text sanitized."""

    symbol: str
    published_ts_utc: datetime
    headline: str
    source: str = "NSE_FILING"
    body: str = ""

    def __post_init__(self) -> None:
        sym = self.symbol.strip().upper()
        if not sym:
            raise ValueError("CorporateFiling symbol must be non-empty")
        object.__setattr__(self, "symbol", sym)
        object.__setattr__(self, "published_ts_utc", parse_strict_utc_timestamp(self.published_ts_utc))
        sanitized_headline = sanitize_filing_text(self.headline, max_chars=240)
        if not sanitized_headline:
            raise ValueError("CorporateFiling headline must be non-empty after sanitization")
        object.__setattr__(self, "headline", sanitized_headline)
        object.__setattr__(self, "body", sanitize_filing_text(self.body, max_chars=800))

    @property
    def headline_sha256(self) -> str:
        return hashlib.sha256(self.headline.encode("utf-8")).hexdigest()

    def is_point_in_time_valid(self, as_of_ts_utc: datetime) -> bool:
        return self.published_ts_utc <= ensure_utc(as_of_ts_utc)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CorporateFiling":
        return cls(
            symbol=str(data["symbol"]),
            published_ts_utc=parse_strict_utc_timestamp(data["published_ts_utc"]),
            headline=str(data["headline"]),
            source=str(data.get("source", "NSE_FILING")),
            body=str(data.get("body", "")),
        )


@dataclass(frozen=True)
class FilingVetoConfig:
    """Configuration for commercial-clean local Indian NLP filing veto."""

    model_id: str = "answerdotai/ModernBERT-base"
    allow_non_commercial: bool = False
    intraday_veto_ttl_seconds: int = 1800
    highvol_risk_scale: float = 0.50
    negative_score_threshold: float = 0.70

    def __post_init__(self) -> None:
        if self.model_id in NON_COMMERCIAL_MODEL_IDS and not self.allow_non_commercial:
            raise ValueError(
                f"Model {self.model_id!r} carries a non-commercial license (CC-BY-NC-SA-4.0). "
                "Set allow_non_commercial=True explicitly for personal R&D only, or use a "
                "commercial-clean base encoder such as 'answerdotai/ModernBERT-base' or "
                "'microsoft/deberta-v3-small'."
            )
        if not (0.0 <= self.highvol_risk_scale <= 1.0):
            raise ValueError("highvol_risk_scale must be within [0, 1]")
        if not (0.0 <= self.negative_score_threshold <= 1.0):
            raise ValueError("negative_score_threshold must be within [0, 1]")
        if self.intraday_veto_ttl_seconds < 180:
            raise ValueError("intraday_veto_ttl_seconds must be >= 180")


class FilingVetoProvider(Protocol):
    model_id: str

    def score_filing(self, filing: CorporateFiling, *, as_of_ts: datetime) -> FilingVetoOverlay: ...


def _ensure_pit(filing: CorporateFiling, as_of_ts: datetime) -> datetime:
    as_of_utc = ensure_utc(as_of_ts)
    if not filing.is_point_in_time_valid(as_of_utc):
        raise ValueError(
            f"PIT violation for {filing.symbol}: filing published {filing.published_ts_utc.isoformat()} "
            f"> as_of_ts {as_of_utc.isoformat()}"
        )
    return as_of_utc


class RubricFilingVetoProvider:
    """Deterministic zero-GPU Indian corporate-filing shock rubric (baseline & fallback)."""

    def __init__(self, config: FilingVetoConfig | None = None) -> None:
        self.config = config or FilingVetoConfig()
        self.model_id = "rubric:nse-shock-v1"

    def score_filing(self, filing: CorporateFiling, *, as_of_ts: datetime) -> FilingVetoOverlay:
        as_of_utc = _ensure_pit(filing, as_of_ts)
        haystack = f"{filing.headline} {filing.body}".lower()
        ttl_sec = compute_filing_veto_ttl_seconds(
            filing.published_ts_utc,
            as_of_utc,
            default_intraday_ttl_seconds=self.config.intraday_veto_ttl_seconds,
        )
        expires_at = as_of_utc + timedelta(seconds=ttl_sec)

        for phrase, category in HARD_VETO_KEYWORDS:
            if phrase in haystack:
                return FilingVetoOverlay(
                    symbol=filing.symbol,
                    as_of_ts=as_of_utc,
                    veto_active=True,
                    risk_scale=0.0,
                    severity="HARD_VETO",
                    category=category,
                    headline_sha256=filing.headline_sha256,
                    sanitized_summary=filing.headline[:160],
                    model_id=self.model_id,
                    expires_at=expires_at,
                )

        for phrase, category in CAUTION_KEYWORDS:
            if phrase in haystack:
                return FilingVetoOverlay(
                    symbol=filing.symbol,
                    as_of_ts=as_of_utc,
                    veto_active=False,
                    risk_scale=self.config.highvol_risk_scale,
                    severity="CAUTION",
                    category=category,
                    headline_sha256=filing.headline_sha256,
                    sanitized_summary=filing.headline[:160],
                    model_id=self.model_id,
                    expires_at=expires_at,
                )

        return FilingVetoOverlay(
            symbol=filing.symbol,
            as_of_ts=as_of_utc,
            veto_active=False,
            risk_scale=1.0,
            severity="NEUTRAL",
            category="ROUTINE",
            headline_sha256=filing.headline_sha256,
            sanitized_summary=filing.headline[:160],
            model_id=self.model_id,
            expires_at=expires_at,
        )


class HFFilingVetoProvider:
    """Lazy-loaded local Hugging Face encoder for Indian corporate-filing shock vetoes.

    Defaults to commercial-clean ``answerdotai/ModernBERT-base``; non-commercial
    ``AI4Invest-Indian-FinBERT`` (``CC-BY-NC-SA-4.0``) is blocked unless
    ``allow_non_commercial=True`` is explicitly set.
    """

    def __init__(
        self,
        config: FilingVetoConfig | None = None,
        *,
        fallback_to_rubric: bool = True,
    ) -> None:
        self.config = config or FilingVetoConfig()
        self.model_id = self.config.model_id
        self.fallback_to_rubric = fallback_to_rubric
        self._rubric = RubricFilingVetoProvider(self.config)
        self._torch: Any = None
        self._tokenizer: Any = None
        self._model: Any = None
        self._device: str = "cpu"

    def _load_model(self) -> None:
        if self._model is not None:
            return
        try:
            import torch
            import transformers
        except ImportError as exc:
            raise RuntimeError(
                "HFFilingVetoProvider requires optional GPU dependencies. "
                "Install them with: pip install -r requirements-gpu.txt"
            ) from exc

        self._torch = torch
        self._device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.float16 if self._device == "cuda" else torch.float32
        self._tokenizer = transformers.AutoTokenizer.from_pretrained(self.config.model_id)
        self._model = transformers.AutoModelForSequenceClassification.from_pretrained(
            self.config.model_id,
            torch_dtype=dtype,
        )
        self._model.to(self._device)
        self._model.eval()
        logger.info("Loaded NLP veto model=%s device=%s dtype=%s", self.config.model_id, self._device, dtype)

    def _negative_probability(self, text: str) -> float:
        self._load_model()
        torch = self._torch
        with torch.no_grad():
            inputs = self._tokenizer(text, return_tensors="pt", truncation=True, max_length=256).to(self._device)
            logits = self._model(**inputs).logits
            probs = torch.softmax(logits, dim=-1).squeeze(0).detach().cpu().tolist()
        if not probs:
            return 0.0
        # Map label id2label dynamically when available; else index 0/2 heuristic
        id2label = getattr(self._model.config, "id2label", {}) or {}
        for idx, label in id2label.items():
            if "neg" in str(label).lower() or "bear" in str(label).lower():
                return float(probs[int(idx)])
        return float(probs[0]) if len(probs) == 2 else float(probs[-1])

    def score_filing(self, filing: CorporateFiling, *, as_of_ts: datetime) -> FilingVetoOverlay:
        as_of_utc = _ensure_pit(filing, as_of_ts)
        # Always enforce deterministic hard-veto keywords first so severe shocks never slip through
        rubric_overlay = self._rubric.score_filing(filing, as_of_ts=as_of_utc)
        if rubric_overlay.veto_active:
            return rubric_overlay

        try:
            neg_prob = self._negative_probability(f"{filing.headline}. {filing.body}".strip())
        except Exception as exc:
            if not self.fallback_to_rubric:
                raise
            logger.warning("HFFilingVetoProvider failed for %s (%s); falling back to rubric", filing.symbol, exc)
            return rubric_overlay

        ttl_sec = compute_filing_veto_ttl_seconds(
            filing.published_ts_utc,
            as_of_utc,
            default_intraday_ttl_seconds=self.config.intraday_veto_ttl_seconds,
        )
        expires_at = as_of_utc + timedelta(seconds=ttl_sec)
        veto_active = neg_prob >= self.config.negative_score_threshold
        if veto_active:
            severity = "HARD_VETO"
            risk_scale = 0.0
        elif neg_prob >= self.config.negative_score_threshold * 0.7:
            severity = "CAUTION"
            risk_scale = self.config.highvol_risk_scale
        else:
            severity = rubric_overlay.severity
            risk_scale = rubric_overlay.risk_scale

        return FilingVetoOverlay(
            symbol=filing.symbol,
            as_of_ts=as_of_utc,
            veto_active=veto_active,
            risk_scale=risk_scale,
            severity=severity,
            category=rubric_overlay.category if severity != "HARD_VETO" else "NLP_NEGATIVE_SHOCK",
            headline_sha256=filing.headline_sha256,
            sanitized_summary=filing.headline[:160],
            model_id=self.model_id,
            expires_at=expires_at,
        )

    def score_batch(self, filings: Sequence[CorporateFiling], *, as_of_ts: datetime) -> list[FilingVetoOverlay]:
        return [self.score_filing(f, as_of_ts=as_of_ts) for f in filings]


__all__ = [
    "CAUTION_KEYWORDS",
    "CorporateFiling",
    "FilingVetoConfig",
    "FilingVetoProvider",
    "HARD_VETO_KEYWORDS",
    "HFFilingVetoProvider",
    "NON_COMMERCIAL_MODEL_IDS",
    "RubricFilingVetoProvider",
    "parse_strict_utc_timestamp",
    "sanitize_filing_text",
]
