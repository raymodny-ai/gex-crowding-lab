"""
统计检验模块

三类检验：
  1. 事件窗检验 (Event Window Test):
     分析 GEX flip 事件后 T+1/3/5/10 日的收益分布，
     使用 t-test 和 bootstrap 判断是否显著异于零

  2. 分层检验 (Stratification Test):
     按 crowding 分位 / VIX 分位 / 标签置信度分层，
     比较各层收益差异是否显著

  3. 置换检验 (Permutation Test):
     随机打乱 GEX proxy 标签的时间顺序，重复回测 N 次，
     检验真实 Sharpe 是否显著高于伪标签分布
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import numpy as np
import pandas as pd
from loguru import logger
from scipy import stats

if TYPE_CHECKING:
    from gex_crowding.backtest.engine import BacktestResult

from gex_crowding.config import PERMUTATION_N


# ══════════════════════════════════════════════════════════════
# 1. 事件窗检验
# ══════════════════════════════════════════════════════════════


def event_window_test(
    prices: pd.Series,
    flip_events: pd.Series,
    windows: list[int] = [1, 3, 5, 10],
) -> pd.DataFrame:
    """
    事件窗检验 — flip 事件后 T+1/3/5/10 日收益分布

    Parameters
    ----------
    prices      : 收盘价序列
    flip_events : bool，flip_cross_down 事件序列
    windows     : 检验窗口列表

    Returns
    -------
    DataFrame with columns:
      window, mean_return, median_return, std_return,
      t_stat, p_value, bootstrap_ci_lower, bootstrap_ci_upper, n_events
    """
    event_dates = flip_events[flip_events].index
    results = []

    for w in windows:
        forward_returns = []
        for ed in event_dates:
            idx = prices.index.get_loc(ed)
            end_idx = idx + w
            if end_idx < len(prices):
                ret = prices.iloc[end_idx] / prices.iloc[idx] - 1
                forward_returns.append(ret)

        if len(forward_returns) < 3:
            results.append({
                "window": w,
                "n_events": len(forward_returns),
                "mean_return": np.nan,
                "median_return": np.nan,
                "std_return": np.nan,
                "t_stat": np.nan,
                "p_value": np.nan,
                "bootstrap_ci_lower": np.nan,
                "bootstrap_ci_upper": np.nan,
            })
            continue

        rets = np.array(forward_returns)

        # t-test: H0 = mean return == 0
        t_stat, p_val = stats.ttest_1samp(rets, 0)

        # Bootstrap CI (95%)
        boot_means = _bootstrap_mean(rets, n_boot=1000)
        ci_lower = np.percentile(boot_means, 2.5)
        ci_upper = np.percentile(boot_means, 97.5)

        results.append({
            "window": w,
            "n_events": len(forward_returns),
            "mean_return": rets.mean(),
            "median_return": np.median(rets),
            "std_return": rets.std(),
            "t_stat": t_stat,
            "p_value": p_val,
            "bootstrap_ci_lower": ci_lower,
            "bootstrap_ci_upper": ci_upper,
        })

    df = pd.DataFrame(results)
    logger.info(f"Event window test: {len(event_dates)} flip events, {len(windows)} windows")
    return df


def _bootstrap_mean(data: np.ndarray, n_boot: int = 1000) -> np.ndarray:
    """Bootstrap 均值分布"""
    rng = np.random.default_rng(42)
    boot_means = np.empty(n_boot)
    n = len(data)
    for i in range(n_boot):
        sample = rng.choice(data, size=n, replace=True)
        boot_means[i] = sample.mean()
    return boot_means


# ══════════════════════════════════════════════════════════════
# 2. 分层检验
# ══════════════════════════════════════════════════════════════


def stratification_test(
    daily_returns: pd.Series,
    stratify_by: pd.Series,
    quantiles: int = 3,
    labels: Optional[list[str]] = None,
) -> pd.DataFrame:
    """
    分层检验 — 按分位分层比较收益差异

    Parameters
    ----------
    daily_returns : 每日收益率
    stratify_by   : 分层依据（如 crowding_score, vix, label_confidence）
    quantiles     : 分位数（默认 3 分位 = 低/中/高）
    labels        : 分层标签名（可选）

    Returns
    -------
    DataFrame: layer, n_days, mean_return, std_return, sharpe, t_stat, p_value
    """
    # 处理非数值分层变量（如 label_confidence）
    if stratify_by.dtype == object:
        groups = stratify_by.unique()
        layer_results = []
        for g in groups:
            mask = stratify_by == g
            layer_rets = daily_returns[mask]
            if len(layer_rets) < 3:
                continue
            t_stat, p_val = stats.ttest_1samp(layer_rets, 0)
            layer_results.append({
                "layer": str(g),
                "n_days": len(layer_rets),
                "mean_return": layer_rets.mean(),
                "std_return": layer_rets.std(),
                "sharpe": (
                    layer_rets.mean() / layer_rets.std() * np.sqrt(252)
                    if layer_rets.std() > 0
                    else 0.0
                ),
                "t_stat": t_stat,
                "p_value": p_val,
            })
        return pd.DataFrame(layer_results)

    # 数值型分层
    try:
        bins = pd.qcut(stratify_by, q=quantiles, labels=labels, duplicates="drop")
    except ValueError:
        bins = pd.cut(stratify_by, bins=quantiles, labels=labels, duplicates="drop")

    layer_results = []
    for layer_name in bins.dropna().unique():
        mask = bins == layer_name
        layer_rets = daily_returns[mask]
        if len(layer_rets) < 3:
            continue
        t_stat, p_val = stats.ttest_1samp(layer_rets, 0)
        layer_results.append({
            "layer": str(layer_name),
            "n_days": len(layer_rets),
            "mean_return": layer_rets.mean(),
            "std_return": layer_rets.std(),
            "sharpe": (
                layer_rets.mean() / layer_rets.std() * np.sqrt(252)
                if layer_rets.std() > 0
                else 0.0
            ),
            "t_stat": t_stat,
            "p_value": p_val,
        })

    df = pd.DataFrame(layer_results)
    logger.info(f"Stratification test: {len(df)} layers")
    return df


def confidence_stratification(
    merged_data: pd.DataFrame,
    daily_returns: pd.Series,
) -> pd.DataFrame:
    """按标签置信度分层的特殊版本"""
    return stratification_test(
        daily_returns=daily_returns,
        stratify_by=merged_data["label_confidence"],
    )


# ══════════════════════════════════════════════════════════════
# 3. 置换检验
# ══════════════════════════════════════════════════════════════


def permutation_test(
    merged_data: pd.DataFrame,
    real_sharpe: float,
    n_permutations: int = PERMUTATION_N,
    random_seed: int = 42,
) -> dict:
    """
    置换检验 — 打乱 GEX 标签顺序，检验真实 Sharpe 是否显著

    Parameters
    ----------
    merged_data   : 合并后的数据（含 gex_label 和 crowding_score）
    real_sharpe   : 真实回测的 Sharpe Ratio
    n_permutations: 置换次数
    random_seed   : 随机种子

    Returns
    -------
    dict: real_sharpe, perm_mean, perm_std, perm_p95, p_value, n_permutations
    """
    from gex_crowding.backtest.engine import BacktestEngine, BacktestSignalInput
    from gex_crowding.backtest.metrics import compute_performance_metrics

    engine = BacktestEngine()
    rng = np.random.default_rng(random_seed)
    perm_sharpes = np.empty(n_permutations)

    gex_label = merged_data["gex_label"].values.copy()
    crowding = merged_data["crowding_score"].values
    close = merged_data["close"]

    for i in range(n_permutations):
        # 打乱 GEX 标签的时间顺序
        shuffled_gex = rng.permutation(gex_label)

        # 生成 Group A 信号（打乱版）
        signal = pd.Series("NEUTRAL", index=merged_data.index)
        gex_mask = shuffled_gex.astype(bool)
        signal[gex_mask & (crowding >= 80)] = "SHORT_SIGNAL"
        signal[gex_mask & (crowding <= 20)] = "LONG_SIGNAL"

        # 回测
        si = BacktestSignalInput.from_signal_series(
            price_close=close, signal=signal
        )
        result = engine.run(si)
        perf = compute_performance_metrics(result)
        perm_sharpes[i] = perf["sharpe_ratio"]

    # p-value: 真实 Sharpe 在伪标签分布中的位置
    p_value = (perm_sharpes >= real_sharpe).mean()

    result = {
        "real_sharpe": real_sharpe,
        "perm_mean": perm_sharpes.mean(),
        "perm_std": perm_sharpes.std(),
        "perm_p5": np.percentile(perm_sharpes, 5),
        "perm_p95": np.percentile(perm_sharpes, 95),
        "p_value": p_value,
        "n_permutations": n_permutations,
        "is_significant_05": p_value < 0.05,
    }

    logger.info(
        f"Permutation test: real_sharpe={real_sharpe:.3f}, "
        f"perm_mean={perm_sharpes.mean():.3f}, p_value={p_value:.4f}"
    )
    return result
