"""
回测绩效指标模块

分两类输出：
  1. 绩效指标 (Performance Metrics):
     - 年化收益率
     - 年化夏普比率
     - 最大回撤
     - 最大回撤持续期
     - Calmar Ratio
     - 胜率
     - 盈亏比
     - 总交易次数

  2. 诊断指标 (Diagnostic Metrics):
     - avg_hold_days: 平均持有天数
     - trades_per_year: 年均交易数
     - regime_coverage: 信号覆盖率（有交易的天数 / 总天数）
     - high_confidence_sample_ratio: 高置信度标签样本比例
     - exit_reason_distribution: 退出原因分布
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from gex_crowding.backtest.engine import BacktestResult


def compute_performance_metrics(result: "BacktestResult") -> dict:
    """
    计算核心绩效指标

    Returns dict with keys:
      annual_return, sharpe_ratio, max_drawdown, max_dd_duration_days,
      calmar_ratio, win_rate, profit_factor, total_trades
    """
    equity = result.equity_curve.dropna()
    daily_ret = result.daily_returns.dropna()
    trades = result.trades

    if len(equity) < 2:
        return _empty_perf_metrics()

    # ── 年化收益率 ────────────────────────────────────────────
    total_days = (equity.index[-1] - equity.index[0]).days
    if total_days <= 0:
        return _empty_perf_metrics()
    years = total_days / 365.25
    total_return = equity.iloc[-1] / equity.iloc[0] - 1
    annual_return = (1 + total_return) ** (1 / years) - 1 if years > 0 else 0.0

    # ── 夏普比率（无风险利率 4%）──────────────────────────────
    rf_daily = 0.04 / 252
    excess_ret = daily_ret - rf_daily
    sharpe = (
        excess_ret.mean() / excess_ret.std() * np.sqrt(252)
        if excess_ret.std() > 0
        else 0.0
    )

    # ── 最大回撤 ──────────────────────────────────────────────
    rolling_max = equity.cummax()
    drawdown = (equity - rolling_max) / rolling_max
    max_dd = drawdown.min()  # 负值
    max_dd_abs = abs(max_dd)

    # 最大回撤持续期
    dd_duration = 0
    max_dd_duration = 0
    for i in range(len(equity)):
        if equity.iloc[i] < rolling_max.iloc[i]:
            dd_duration += 1
            max_dd_duration = max(max_dd_duration, dd_duration)
        else:
            dd_duration = 0

    # ── Calmar Ratio ──────────────────────────────────────────
    calmar = annual_return / max_dd_abs if max_dd_abs > 0 else 0.0

    # ── 胜率与盈亏比 ─────────────────────────────────────────
    if len(trades) > 0:
        pnls = [t.pnl_pct for t in trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        win_rate = len(wins) / len(pnls) if pnls else 0.0
        avg_win = np.mean(wins) if wins else 0.0
        avg_loss = abs(np.mean(losses)) if losses else 1e-9
        profit_factor = avg_win / avg_loss if avg_loss > 0 else 0.0
    else:
        win_rate = 0.0
        profit_factor = 0.0

    return {
        "annual_return": annual_return,
        "sharpe_ratio": sharpe,
        "max_drawdown": max_dd,
        "max_dd_duration_days": max_dd_duration,
        "calmar_ratio": calmar,
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "total_trades": len(trades),
        "total_return": total_return,
    }


def compute_diagnostic_metrics(result: "BacktestResult") -> dict:
    """
    计算诊断指标

    Returns dict with keys:
      avg_hold_days, trades_per_year, regime_coverage,
      high_confidence_sample_ratio, exit_reason_distribution,
      long_trades, short_trades
    """
    trades = result.trades
    equity = result.equity_curve.dropna()

    if len(equity) < 2:
        return _empty_diag_metrics()

    total_days = (equity.index[-1] - equity.index[0]).days
    years = total_days / 365.25 if total_days > 0 else 1.0

    # ── 平均持有天数 ─────────────────────────────────────────
    hold_days = [t.hold_days for t in trades]
    avg_hold = np.mean(hold_days) if hold_days else 0.0

    # ── 年均交易数 ───────────────────────────────────────────
    trades_per_year = len(trades) / years if years > 0 else 0.0

    # ── 退出原因分布 ─────────────────────────────────────────
    exit_reasons: dict[str, int] = {}
    for t in trades:
        exit_reasons[t.exit_reason] = exit_reasons.get(t.exit_reason, 0) + 1

    # ── 方向分布 ─────────────────────────────────────────────
    n_long = len(result.long_trades)
    n_short = len(result.short_trades)

    return {
        "avg_hold_days": avg_hold,
        "trades_per_year": trades_per_year,
        "total_days": total_days,
        "exit_reason_distribution": exit_reasons,
        "long_trades": n_long,
        "short_trades": n_short,
    }


def compute_high_confidence_ratio(
    merged_data: pd.DataFrame,
    trades: list,
) -> float:
    """
    计算交易中高置信度标签样本的比例

    Parameters
    ----------
    merged_data : 包含 label_confidence 列的合并数据
    trades      : BacktestResult.trades
    """
    if not trades or "label_confidence" not in merged_data.columns:
        return 0.0

    high_conf_dates = set(
        merged_data[merged_data["label_confidence"] == "high"].index.date
    )
    trade_dates = set(t.entry_date.date() for t in trades)
    if not trade_dates:
        return 0.0

    overlap = trade_dates & high_conf_dates
    return len(overlap) / len(trade_dates)


def format_metrics_table(perf: dict, diag: dict) -> str:
    """格式化为可读的表格字符串"""
    lines = [
        "=" * 60,
        "  回测绩效报告",
        "=" * 60,
        f"  年化收益率:      {perf.get('annual_return', 0):>8.2%}",
        f"  夏普比率:        {perf.get('sharpe_ratio', 0):>8.3f}",
        f"  最大回撤:        {perf.get('max_drawdown', 0):>8.2%}",
        f"  最大回撤持续:    {perf.get('max_dd_duration_days', 0):>5d} 天",
        f"  Calmar Ratio:    {perf.get('calmar_ratio', 0):>8.3f}",
        f"  胜率:            {perf.get('win_rate', 0):>8.2%}",
        f"  盈亏比:          {perf.get('profit_factor', 0):>8.3f}",
        f"  总交易数:        {perf.get('total_trades', 0):>8d}",
        f"  总收益率:        {perf.get('total_return', 0):>8.2%}",
        "-" * 60,
        "  诊断指标",
        "-" * 60,
        f"  平均持有天数:    {diag.get('avg_hold_days', 0):>8.1f}",
        f"  年均交易数:      {diag.get('trades_per_year', 0):>8.1f}",
        f"  做多交易数:      {diag.get('long_trades', 0):>8d}",
        f"  做空交易数:      {diag.get('short_trades', 0):>8d}",
        f"  退出原因分布:",
    ]
    for reason, count in diag.get("exit_reason_distribution", {}).items():
        lines.append(f"    {reason:<16s}: {count:>5d}")
    lines.append("=" * 60)
    return "\n".join(lines)


def _empty_perf_metrics() -> dict:
    return {
        "annual_return": 0.0,
        "sharpe_ratio": 0.0,
        "max_drawdown": 0.0,
        "max_dd_duration_days": 0,
        "calmar_ratio": 0.0,
        "win_rate": 0.0,
        "profit_factor": 0.0,
        "total_trades": 0,
        "total_return": 0.0,
    }


def _empty_diag_metrics() -> dict:
    return {
        "avg_hold_days": 0.0,
        "trades_per_year": 0.0,
        "total_days": 0,
        "exit_reason_distribution": {},
        "long_trades": 0,
        "short_trades": 0,
    }
