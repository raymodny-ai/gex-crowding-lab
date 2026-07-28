"""
绩效日志器 — PerformanceLogger

paper_sim 下记录每日权益快照、收益率、drawdown、heat、target_weight。
生成 runtime_vs_backtest 偏差报告。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.runtime.state_store import RuntimeStateStore


@dataclass
class PerformanceSnapshot:
    """绩效快照"""
    date: pd.Timestamp
    equity: float
    daily_return: float
    cumulative_return: float
    max_drawdown: float
    target_weight: float

    def to_dict(self) -> dict:
        return {
            "date": self.date.isoformat(),
            "equity": self.equity,
            "daily_return": self.daily_return,
            "cumulative_return": self.cumulative_return,
            "max_drawdown": self.max_drawdown,
            "target_weight": self.target_weight,
        }


class PerformanceLogger:
    """
    绩效日志器

    从 RuntimeStateStore 加载权益曲线并计算绩效指标。
    """

    def __init__(self, state_store: Optional[RuntimeStateStore] = None):
        self._store = state_store or RuntimeStateStore()

    def get_latest_snapshot(self) -> Optional[PerformanceSnapshot]:
        """获取最新绩效快照"""
        df = self._store.load_equity_curve()
        if df.empty:
            return None

        latest = df.iloc[-1]
        equity = float(latest["equity"])
        daily_ret = float(latest.get("daily_return", 0))
        target_w = float(latest.get("target_weight", 0))

        # 累计收益率
        first_equity = float(df.iloc[0]["equity"])
        cum_ret = (equity - first_equity) / first_equity if first_equity > 0 else 0.0

        # 最大回撤
        max_dd = self._compute_max_drawdown(df)

        return PerformanceSnapshot(
            date=pd.Timestamp(latest["date"]),
            equity=equity,
            daily_return=daily_ret,
            cumulative_return=cum_ret,
            max_drawdown=max_dd,
            target_weight=target_w,
        )

    def get_performance_summary(self) -> dict[str, Any]:
        """获取绩效摘要"""
        df = self._store.load_equity_curve()
        if df.empty:
            return {"has_data": False}

        equities = df["equity"].values
        returns = df["daily_return"].values if "daily_return" in df.columns else np.diff(equities) / equities[:-1]

        return {
            "has_data": True,
            "total_days": len(df),
            "start_equity": float(equities[0]),
            "current_equity": float(equities[-1]),
            "cumulative_return": float((equities[-1] - equities[0]) / equities[0]) if equities[0] > 0 else 0,
            "max_drawdown": self._compute_max_drawdown(df),
            "sharpe_ratio": self._compute_sharpe(returns),
            "avg_daily_return": float(np.mean(returns)) if len(returns) > 0 else 0,
            "std_daily_return": float(np.std(returns)) if len(returns) > 0 else 0,
        }

    def compare_with_backtest(self, backtest_equity: pd.Series) -> dict[str, Any]:
        """
        对比 runtime 与回测权益曲线

        Parameters
        ----------
        backtest_equity : 回测权益曲线 (index=date, values=equity)
        """
        runtime_df = self._store.load_equity_curve()
        if runtime_df.empty:
            return {"comparable": False, "reason": "no runtime data"}

        runtime_df["date"] = pd.to_datetime(runtime_df["date"]).dt.date
        backtest_df = backtest_equity.reset_index()
        backtest_df.columns = ["date", "equity_bt"]
        backtest_df["date"] = pd.to_datetime(backtest_df["date"]).dt.date

        merged = runtime_df.merge(backtest_df, on="date", how="inner")
        if merged.empty:
            return {"comparable": False, "reason": "no overlapping dates"}

        rt_ret = (merged["equity"].iloc[-1] - merged["equity"].iloc[0]) / merged["equity"].iloc[0]
        bt_ret = (merged["equity_bt"].iloc[-1] - merged["equity_bt"].iloc[0]) / merged["equity_bt"].iloc[0]

        return {
            "comparable": True,
            "overlapping_days": len(merged),
            "runtime_return": round(rt_ret, 4),
            "backtest_return": round(bt_ret, 4),
            "return_diff": round(rt_ret - bt_ret, 4),
        }

    @staticmethod
    def _compute_max_drawdown(df: pd.DataFrame) -> float:
        """计算最大回撤"""
        if df.empty:
            return 0.0
        equities = df["equity"].values
        peaks = np.maximum.accumulate(equities)
        drawdowns = (equities - peaks) / peaks
        return float(np.min(drawdowns)) if len(drawdowns) > 0 else 0.0

    @staticmethod
    def _compute_sharpe(returns: np.ndarray, rf: float = 0.0) -> float:
        """计算年化 Sharpe 比率"""
        if len(returns) < 2:
            return 0.0
        excess = returns - rf / 252
        if np.std(excess) == 0:
            return 0.0
        return float(np.mean(excess) / np.std(excess) * np.sqrt(252))
