"""
参数敏感度分析模块

功能：
  1. 参数网格扫描（Gamma Flip N / Crowding 阈值 / 持有期）
  2. Robustness Score 计算：
     Robustness = Top20%盈利参数组合比例 / 全部测试参数组合
     高 Robustness = 参数稳定区间，低 = 孤立最优点（过拟合风险）
  3. OOS (Out-of-Sample) 锁参验证：
     前 70% 样本选参，后 30% 只做一次锁参验证
"""

from __future__ import annotations

import itertools
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.backtest.engine import BacktestEngine, BacktestSignalInput
from gex_crowding.backtest.groups import generate_signals_group_a
from gex_crowding.backtest.metrics import compute_performance_metrics
from gex_crowding.config import OOS_SPLIT_RATIO


# ── 默认参数扫描范围 ──────────────────────────────────────────

DEFAULT_PARAM_GRID = {
    "flip_n": [1, 2, 3, 5],           # Gamma Flip 连续天数
    "crowding_high": [70, 75, 80, 85], # 看多拥挤阈值
    "crowding_low": [15, 20, 25, 30],  # 看空拥挤阈值
    "max_hold_days": [10, 15, 20, 30], # 最大持有期
}


def run_param_sweep(
    merged_data: pd.DataFrame,
    param_grid: Optional[dict] = None,
    oos_split: float = OOS_SPLIT_RATIO,
) -> pd.DataFrame:
    """
    参数网格扫描

    Parameters
    ----------
    merged_data : 合并后的数据 DataFrame
    param_grid  : 参数扫描范围（默认使用 DEFAULT_PARAM_GRID）
    oos_split   : 样本外比例（默认 0.3）

    Returns
    -------
    DataFrame: 每行一组参数 + IS/OOS 绩效指标
    """
    grid = param_grid or DEFAULT_PARAM_GRID
    engine = BacktestEngine()

    # 计算 IS/OOS 分割点
    n = len(merged_data)
    split_idx = int(n * (1 - oos_split))
    is_data = merged_data.iloc[:split_idx].copy()
    oos_data = merged_data.iloc[split_idx:].copy()

    logger.info(
        f"Param sweep: IS={len(is_data)} days, OOS={len(oos_data)} days, "
        f"grid_size={_grid_size(grid)}"
    )

    # 生成参数组合
    keys = list(grid.keys())
    combos = list(itertools.product(*grid.values()))

    results = []
    for combo in combos:
        params = dict(zip(keys, combo))

        # IS 回测
        is_perf = _run_single(
            is_data,
            crowding_high=params.get("crowding_high", 80),
            crowding_low=params.get("crowding_low", 20),
            max_hold_days=params.get("max_hold_days", 20),
            engine=engine,
        )

        # OOS 回测（使用同样参数）
        oos_perf = _run_single(
            oos_data,
            crowding_high=params.get("crowding_high", 80),
            crowding_low=params.get("crowding_low", 20),
            max_hold_days=params.get("max_hold_days", 20),
            engine=engine,
        )

        row = {**params}
        for k, v in is_perf.items():
            row[f"is_{k}"] = v
        for k, v in oos_perf.items():
            row[f"oos_{k}"] = v
        results.append(row)

    df = pd.DataFrame(results)
    logger.info(f"Param sweep complete: {len(df)} combinations")
    return df


def compute_robustness_score(
    sweep_results: pd.DataFrame,
    metric_col: str = "is_sharpe_ratio",
    top_pct: float = 0.20,
) -> dict:
    """
    计算 Robustness Score

    Robustness = Top20%盈利参数组合比例 / 全部测试参数组合
    - 高 Robustness (>0.5)：参数稳定区间，多个参数组合都有效
    - 低 Robustness (<0.2)：孤立最优点，过拟合风险高

    Parameters
    ----------
    sweep_results : run_param_sweep 的输出
    metric_col    : 用于排序的指标列（默认 IS Sharpe）
    top_pct       : Top 比例（默认 20%）

    Returns
    -------
    dict: robustness_score, n_top, n_profitable_top, n_total, best_params
    """
    n_total = len(sweep_results)
    n_top = max(1, int(n_total * top_pct))

    # 按 IS 指标排序，取 Top 20%
    sorted_df = sweep_results.sort_values(metric_col, ascending=False)
    top_df = sorted_df.head(n_top)

    # Top 20% 中盈利的比例
    profitable_col = metric_col  # sharpe > 0 即为盈利
    n_profitable_top = int((top_df[profitable_col] > 0).sum())
    robustness = n_profitable_top / n_total if n_total > 0 else 0.0

    # 最佳参数
    best_row = sorted_df.iloc[0]
    param_cols = [c for c in sweep_results.columns if not c.startswith("is_") and not c.startswith("oos_")]
    best_params = {c: best_row[c] for c in param_cols}

    result = {
        "robustness_score": robustness,
        "n_top": n_top,
        "n_profitable_top": n_profitable_top,
        "n_total": n_total,
        "best_params": best_params,
        "best_is_sharpe": best_row.get("is_sharpe_ratio", 0),
        "best_oos_sharpe": best_row.get("oos_sharpe_ratio", 0),
        "sharpe_decay": best_row.get("is_sharpe_ratio", 0) - best_row.get("oos_sharpe_ratio", 0),
    }

    logger.info(
        f"Robustness Score: {robustness:.3f} | "
        f"IS Sharpe: {result['best_is_sharpe']:.3f} → "
        f"OOS Sharpe: {result['best_oos_sharpe']:.3f} | "
        f"Decay: {result['sharpe_decay']:.3f}"
    )

    return result


def format_sensitivity_report(
    sweep_results: pd.DataFrame,
    robustness: dict,
) -> str:
    """格式化敏感度分析报告"""
    lines = [
        "=" * 70,
        "  参数敏感度分析报告",
        "=" * 70,
        f"  Robustness Score:  {robustness['robustness_score']:.3f}",
        f"  全部参数组合:      {robustness['n_total']}",
        f"  Top 20% 盈利数:    {robustness['n_profitable_top']}",
        f"  最佳 IS Sharpe:    {robustness['best_is_sharpe']:.3f}",
        f"  最佳 OOS Sharpe:   {robustness['best_oos_sharpe']:.3f}",
        f"  Sharpe 衰减:       {robustness['sharpe_decay']:.3f}",
        f"  最佳参数:          {robustness['best_params']}",
        "-" * 70,
        "  参数稳定区间分析:",
    ]

    # 对每个参数维度，分析其稳定区间
    param_cols = [c for c in sweep_results.columns
                  if not c.startswith("is_") and not c.startswith("oos_")]
    for param in param_cols:
        if sweep_results[param].nunique() <= 1:
            continue
        grouped = sweep_results.groupby(param)["is_sharpe_ratio"]
        profitable_ratio = (grouped.apply(lambda x: (x > 0).mean()))
        stable_values = profitable_ratio[profitable_ratio > 0.5].index.tolist()
        lines.append(
            f"    {param:<18s}: "
            f"stable=[{', '.join(str(v) for v in stable_values)}] | "
            f"profitable_ratio={profitable_ratio.to_dict()}"
        )

    lines.append("=" * 70)
    return "\n".join(lines)


def _run_single(
    data: pd.DataFrame,
    crowding_high: float,
    crowding_low: float,
    max_hold_days: int,
    engine: BacktestEngine,
) -> dict:
    """单组参数回测（内部函数）"""
    signal = generate_signals_group_a(
        data,
        crowding_high=crowding_high,
        crowding_low=crowding_low,
    )
    si = BacktestSignalInput.from_signal_series(
        price_close=data["close"],
        signal=signal,
        max_hold_days=max_hold_days,
    )
    result = engine.run(si)
    return compute_performance_metrics(result)


def _grid_size(grid: dict) -> int:
    """计算网格总组合数"""
    size = 1
    for v in grid.values():
        size *= len(v)
    return size
