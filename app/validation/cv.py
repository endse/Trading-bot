from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import combinations
from typing import Callable, List, Sequence, Tuple

from app.validation.stats import per_period_sharpe


@dataclass(frozen=True)
class CPCVResult:
    n_blocks: int
    k_test: int
    n_splits: int
    n_paths: int
    path_sharpes_daily: tuple[float, ...]
    path_sharpes_annualized: tuple[float, ...]
    median_sharpe_annualized: float
    p10_sharpe_annualized: float
    losing_paths: int


@dataclass(frozen=True)
class WFOResult:
    window_is_returns: tuple[float, ...]
    window_oos_returns: tuple[float, ...]
    wfe: float
    positive_window_ratio: float


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return ordered[lo]
    frac = pos - lo
    return ordered[lo] + frac * (ordered[hi] - ordered[lo])


def _partition_indices(n_samples: int, n_blocks: int) -> List[Tuple[int, int]]:
    if n_blocks < 2:
        raise ValueError("n_blocks must be >= 2")
    if n_samples < n_blocks:
        raise ValueError(f"n_samples ({n_samples}) must be >= n_blocks ({n_blocks})")
    base = n_samples // n_blocks
    rem = n_samples % n_blocks
    bounds: List[Tuple[int, int]] = []
    start = 0
    for i in range(n_blocks):
        size = base + (1 if i < rem else 0)
        bounds.append((start, start + size))
        start += size
    return bounds


class PurgedKFold:
    """Stage 1: Purged & Embargoed K-Fold CV (Lopez de Prado, 2018, Ch. 7)."""

    def __init__(
        self,
        n_splits: int = 5,
        *,
        embargo_pct: float = 0.02,
        lookback_bars: int = 0,
        max_hold_bars: int = 0,
    ) -> None:
        if n_splits < 2:
            raise ValueError("n_splits must be >= 2")
        self.n_splits = n_splits
        self.embargo_pct = max(0.0, embargo_pct)
        self.lookback_bars = max(0, lookback_bars)
        self.max_hold_bars = max(0, max_hold_bars)

    def embargo_size(self, n_samples: int) -> int:
        return max(math.ceil(self.embargo_pct * n_samples), self.lookback_bars + self.max_hold_bars)

    def split(
        self,
        n_samples: int,
        label_spans: Sequence[Tuple[int, int]] | None = None,
    ) -> List[Tuple[List[int], List[int]]]:
        spans = list(label_spans) if label_spans is not None else [(i, i) for i in range(n_samples)]
        if len(spans) != n_samples:
            raise ValueError(f"label_spans length ({len(spans)}) != n_samples ({n_samples})")
        embargo = self.embargo_size(n_samples)
        blocks = _partition_indices(n_samples, self.n_splits)

        splits: List[Tuple[List[int], List[int]]] = []
        for t_start, t_end in blocks:
            test_idx = list(range(t_start, t_end))
            last_test = t_end - 1
            embargo_end = last_test + embargo
            train_idx: List[int] = []
            for i in range(n_samples):
                if t_start <= i < t_end:
                    continue
                s0, s1 = spans[i]
                # Purge any sample whose label interval overlaps [t_start, last_test]
                if not (s1 < t_start or s0 > last_test):
                    continue
                # Embargo samples immediately following the test fold
                if last_test < i <= embargo_end:
                    continue
                train_idx.append(i)
            splits.append((train_idx, test_idx))
        return splits


class CombinatorialPurgedCV:
    """Stage 2: Combinatorial Purged CV assembling complete non-overlapping OOS paths."""

    def __init__(
        self,
        n_blocks: int = 10,
        k_test: int = 2,
        *,
        embargo_pct: float = 0.02,
        lookback_bars: int = 0,
        max_hold_bars: int = 0,
        annualization_factor: float = 252.0,
    ) -> None:
        if k_test < 1 or k_test >= n_blocks:
            raise ValueError(f"Invalid CPCV configuration: N={n_blocks}, k={k_test}")
        self.n_blocks = n_blocks
        self.k_test = k_test
        self.embargo_pct = max(0.0, embargo_pct)
        self.lookback_bars = max(0, lookback_bars)
        self.max_hold_bars = max(0, max_hold_bars)
        self.annualization_factor = annualization_factor

    @property
    def n_splits(self) -> int:
        return math.comb(self.n_blocks, self.k_test)

    @property
    def n_paths(self) -> int:
        return math.comb(self.n_blocks - 1, self.k_test - 1)

    def split(
        self,
        n_samples: int,
        label_spans: Sequence[Tuple[int, int]] | None = None,
    ) -> List[Tuple[List[int], List[int], Tuple[int, ...]]]:
        spans = list(label_spans) if label_spans is not None else [(i, i) for i in range(n_samples)]
        if len(spans) != n_samples:
            raise ValueError("label_spans length must equal n_samples")
        blocks = _partition_indices(n_samples, self.n_blocks)
        embargo = max(math.ceil(self.embargo_pct * n_samples), self.lookback_bars + self.max_hold_bars)

        out: List[Tuple[List[int], List[int], Tuple[int, ...]]] = []
        for test_blocks in combinations(range(self.n_blocks), self.k_test):
            test_ranges = [blocks[b] for b in test_blocks]
            test_idx: List[int] = []
            for a, b in test_ranges:
                test_idx.extend(range(a, b))
            test_set = set(test_idx)

            train_idx: List[int] = []
            for i in range(n_samples):
                if i in test_set:
                    continue
                s0, s1 = spans[i]
                excluded = False
                for t_start, t_end in test_ranges:
                    last_test = t_end - 1
                    if not (s1 < t_start or s0 > last_test):
                        excluded = True
                        break
                    if last_test < i <= last_test + embargo:
                        excluded = True
                        break
                if not excluded:
                    train_idx.append(i)
            out.append((train_idx, test_idx, test_blocks))
        return out

    def evaluate_returns(
        self,
        daily_returns: Sequence[float],
        *,
        path_eval_fn: Callable[[List[int], List[int]], Sequence[float]] | None = None,
    ) -> CPCVResult:
        n = len(daily_returns)
        blocks = _partition_indices(n, self.n_blocks)
        splits = self.split(n)
        n_paths = self.n_paths
        path_blocks: List[List[Sequence[float] | None]] = [[None] * self.n_blocks for _ in range(n_paths)]
        block_cursors = [0] * self.n_blocks

        for train_idx, test_idx, test_block_ids in splits:
            if path_eval_fn is not None:
                split_oos = list(path_eval_fn(train_idx, test_idx))
                offset = 0
                for b_id in test_block_ids:
                    size = blocks[b_id][1] - blocks[b_id][0]
                    p_idx = block_cursors[b_id]
                    path_blocks[p_idx][b_id] = split_oos[offset : offset + size]
                    block_cursors[b_id] += 1
                    offset += size
            else:
                for b_id in test_block_ids:
                    a, b = blocks[b_id]
                    p_idx = block_cursors[b_id]
                    path_blocks[p_idx][b_id] = list(daily_returns[a:b])
                    block_cursors[b_id] += 1

        daily_sharpes: List[float] = []
        ann_sharpes: List[float] = []
        ann_sqrt = math.sqrt(self.annualization_factor)
        for p in range(n_paths):
            stitched: List[float] = []
            for seg in path_blocks[p]:
                if seg is not None:
                    stitched.extend(seg)
            sr_d = per_period_sharpe(stitched)
            daily_sharpes.append(sr_d)
            ann_sharpes.append(sr_d * ann_sqrt)

        med = _percentile(ann_sharpes, 50.0)
        p10 = _percentile(ann_sharpes, 10.0)
        losing = sum(1 for sr in ann_sharpes if sr <= 0.0)
        return CPCVResult(
            n_blocks=self.n_blocks,
            k_test=self.k_test,
            n_splits=len(splits),
            n_paths=n_paths,
            path_sharpes_daily=tuple(daily_sharpes),
            path_sharpes_annualized=tuple(ann_sharpes),
            median_sharpe_annualized=med,
            p10_sharpe_annualized=p10,
            losing_paths=losing,
        )


def split_holdout_vault(n_samples: int, *, holdout_pct: float = 0.15) -> Tuple[Tuple[int, int], Tuple[int, int]]:
    """Split timeline into (dev_slice, locked_holdout_vault_slice)."""
    if not (0.05 <= holdout_pct <= 0.40):
        raise ValueError("holdout_pct must be within [0.05, 0.40]")
    cut = max(1, int(round(n_samples * (1.0 - holdout_pct))))
    return (0, cut), (cut, n_samples)


class WalkForwardOptimizer:
    """Stage 3: Anchored or rolling Walk-Forward Efficiency evaluator."""

    def __init__(
        self,
        *,
        is_window: int = 126,
        oos_window: int = 21,
        anchored: bool = True,
        annualization_factor: float = 252.0,
    ) -> None:
        if is_window < 5 or oos_window < 1:
            raise ValueError("Invalid WFO window sizes")
        self.is_window = is_window
        self.oos_window = oos_window
        self.anchored = anchored
        self.annualization_factor = annualization_factor

    def evaluate(self, daily_returns: Sequence[float]) -> WFOResult:
        n = len(daily_returns)
        is_rets: List[float] = []
        oos_rets: List[float] = []
        pos = self.is_window
        while pos + self.oos_window <= n:
            is_start = 0 if self.anchored else max(0, pos - self.is_window)
            is_slice = daily_returns[is_start:pos]
            oos_slice = daily_returns[pos : pos + self.oos_window]
            is_mean = sum(is_slice) / len(is_slice)
            oos_mean = sum(oos_slice) / len(oos_slice)
            is_rets.append(is_mean * self.annualization_factor)
            oos_rets.append(oos_mean * self.annualization_factor)
            pos += self.oos_window

        if not is_rets:
            return WFOResult((), (), 0.0, 0.0)
        avg_is = sum(is_rets) / len(is_rets)
        avg_oos = sum(oos_rets) / len(oos_rets)
        wfe = (avg_oos / avg_is) if abs(avg_is) > 1e-12 else 0.0
        pos_ratio = sum(1 for r in oos_rets if r > 0.0) / len(oos_rets)
        return WFOResult(
            window_is_returns=tuple(is_rets),
            window_oos_returns=tuple(oos_rets),
            wfe=wfe,
            positive_window_ratio=pos_ratio,
        )
