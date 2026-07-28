"""
回测引擎 — 标准化信号接口（与 VectorBT 解耦）

设计原则：
  - engine.py 只接收标准化信号输入，不依赖 signal_matrix 或 labels 模块
  - 支持 4 种止损机制（可叠加）：
    1. 固定百分比止损 (sl_stop)
    2. ATR 止损 (atr_period × atr_mult)
    3. 信号反转止损（信号变为相反方向时强制退出）
    4. 最大持有期退出 (max_hold_days)
  - 返回 BacktestResult 供 metrics.py 和 stat_tests.py 消费

标准化输入字段：
  price_close    : 收盘价序列
  long_entries   : bool，是否在该日做多入场
  long_exits     : bool，是否在该日平多仓
  short_entries  : bool，是否在该日做空入场
  short_exits    : bool，是否在该日平空仓
  sl_stop        : 固定百分比止损
  tp_stop        : 固定百分比止盈
  fees           : 手续费（每边）
  slippage       : 滑点（每边）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import (
    BACKTEST_ATR_MULT,
    BACKTEST_ATR_PERIOD,
    BACKTEST_FEES,
    BACKTEST_INITIAL_CASH,
    BACKTEST_MAX_HOLD_DAYS,
    BACKTEST_SLIPPAGE,
    BACKTEST_SL_STOP,
    BACKTEST_TP_STOP,
)


@dataclass
class BacktestSignalInput:
    """标准化信号输入"""

    price_close: pd.Series
    long_entries: pd.Series   # bool
    long_exits: pd.Series     # bool
    short_entries: pd.Series  # bool
    short_exits: pd.Series    # bool
    price_high: Optional[pd.Series] = None   # 用于 ATR 计算
    price_low: Optional[pd.Series] = None    # 用于 ATR 计算
    sl_stop: float = BACKTEST_SL_STOP
    tp_stop: float = BACKTEST_TP_STOP
    atr_period: int = BACKTEST_ATR_PERIOD
    atr_mult: float = BACKTEST_ATR_MULT
    max_hold_days: int = BACKTEST_MAX_HOLD_DAYS
    fees: float = BACKTEST_FEES
    slippage: float = BACKTEST_SLIPPAGE
    initial_cash: float = BACKTEST_INITIAL_CASH
    metadata: dict = field(default_factory=dict)

    @classmethod
    def from_signal_series(
        cls,
        price_close: pd.Series,
        signal: pd.Series,
        price_high: Optional[pd.Series] = None,
        price_low: Optional[pd.Series] = None,
        **kwargs,
    ) -> "BacktestSignalInput":
        """
        从信号序列（SHORT_SIGNAL/LONG_SIGNAL/...）自动生成入场/出场信号

        规则：
          - LONG_SIGNAL  → long_entry=True（持续到信号改变）
          - SHORT_SIGNAL → short_entry=True（持续到信号改变）
          - 信号变化时自动触发前一个方向的 exit
        """
        # 编码信号方向
        long_active = signal == "LONG_SIGNAL"
        short_active = signal == "SHORT_SIGNAL"

        # 入场：信号从非 active 转为 active
        long_entries = long_active & ~long_active.shift(1, fill_value=False)
        short_entries = short_active & ~short_active.shift(1, fill_value=False)

        # 出场：信号从 active 转为非 active
        long_exits = long_active.shift(1, fill_value=False) & ~long_active
        short_exits = short_active.shift(1, fill_value=False) & ~short_active

        return cls(
            price_close=price_close,
            long_entries=long_entries,
            long_exits=long_exits,
            short_entries=short_entries,
            short_exits=short_exits,
            price_high=price_high,
            price_low=price_low,
            **kwargs,
        )


@dataclass
class TradeRecord:
    """单笔交易记录"""
    entry_date: pd.Timestamp
    exit_date: pd.Timestamp
    direction: str        # "long" or "short"
    entry_price: float
    exit_price: float
    pnl_pct: float        # 收益率（扣除费用和滑点后）
    hold_days: int
    exit_reason: str      # "signal" / "sl_stop" / "tp_stop" / "atr_stop" / "max_hold"


@dataclass
class BacktestResult:
    """回测结果"""
    equity_curve: pd.Series      # 净值曲线
    daily_returns: pd.Series     # 每日收益率
    trades: list[TradeRecord]    # 交易记录列表
    signal_input: BacktestSignalInput  # 原始信号输入（供诊断用）

    @property
    def total_trades(self) -> int:
        return len(self.trades)

    @property
    def long_trades(self) -> list[TradeRecord]:
        return [t for t in self.trades if t.direction == "long"]

    @property
    def short_trades(self) -> list[TradeRecord]:
        return [t for t in self.trades if t.direction == "short"]

    def summary(self) -> dict:
        """快速摘要"""
        from gex_crowding.backtest.metrics import (
            compute_diagnostic_metrics,
            compute_performance_metrics,
        )
        perf = compute_performance_metrics(self)
        diag = compute_diagnostic_metrics(self)
        return {**perf, **diag}


class BacktestEngine:
    """
    事件驱动回测引擎（纯 pandas/numpy 实现，不依赖 vectorbt）

    支持 4 种止损机制：
      1. 固定百分比止损 / 止盈
      2. ATR 止损
      3. 信号反转止损（内置于 signal 生成逻辑）
      4. 最大持有期退出

    使用方式：
      engine = BacktestEngine()
      result = engine.run(signal_input)
    """

    def run(self, si: BacktestSignalInput) -> BacktestResult:
        """
        执行回测，返回 BacktestResult
        """
        prices = si.price_close.values
        highs = si.price_high.values if si.price_high is not None else prices
        lows = si.price_low.values if si.price_low is not None else prices
        n = len(prices)

        # ATR 计算（如果有 high/low）
        if si.price_high is not None and si.price_low is not None:
            tr = np.maximum(
                highs - lows,
                np.maximum(
                    np.abs(highs - np.roll(prices, 1)),
                    np.abs(lows - np.roll(prices, 1)),
                ),
            )
            tr[0] = highs[0] - lows[0]
            atr = pd.Series(tr, index=si.price_close.index).rolling(
                si.atr_period, min_periods=1
            ).mean().values
            atr_stop_distance = atr * si.atr_mult
        else:
            atr_stop_distance = np.full(n, np.nan)

        # 状态追踪
        cash = si.initial_cash
        position = 0         # +1=long, -1=short, 0=flat
        entry_price = 0.0
        entry_idx = 0
        equity = np.full(n, np.nan)
        trades: list[TradeRecord] = []

        long_entries = si.long_entries.values
        long_exits = si.long_exits.values
        short_entries = si.short_entries.values
        short_exits = si.short_exits.values

        for i in range(n):
            price = prices[i]

            # 检查止损/止盈/最大持有期
            if position != 0:
                hold_days = i - entry_idx
                pnl_pct_raw = (
                    (price - entry_price) / entry_price
                    if position == 1
                    else (entry_price - price) / entry_price
                )
                exit_reason = None

                # 最大持有期
                if hold_days >= si.max_hold_days:
                    exit_reason = "max_hold"

                # 固定百分比止损
                if exit_reason is None and pnl_pct_raw <= -si.sl_stop:
                    exit_reason = "sl_stop"

                # 固定百分比止盈
                if exit_reason is None and pnl_pct_raw >= si.tp_stop:
                    exit_reason = "tp_stop"

                # ATR 止损
                if exit_reason is None and not np.isnan(atr_stop_distance[i]):
                    if position == 1 and price < entry_price - atr_stop_distance[i]:
                        exit_reason = "atr_stop"
                    elif position == -1 and price > entry_price + atr_stop_distance[i]:
                        exit_reason = "atr_stop"

                # 信号反转退出
                if exit_reason is None:
                    if position == 1 and (long_exits[i] or short_entries[i]):
                        exit_reason = "signal"
                    elif position == -1 and (short_exits[i] or long_entries[i]):
                        exit_reason = "signal"

                if exit_reason is not None:
                    # 平仓
                    pnl = self._calc_pnl(position, entry_price, price, si.fees, si.slippage)
                    cash *= 1 + pnl
                    trades.append(TradeRecord(
                        entry_date=si.price_close.index[entry_idx],
                        exit_date=si.price_close.index[i],
                        direction="long" if position == 1 else "short",
                        entry_price=entry_price,
                        exit_price=price,
                        pnl_pct=pnl,
                        hold_days=hold_days,
                        exit_reason=exit_reason,
                    ))
                    position = 0

            # 入场
            if position == 0:
                if long_entries[i]:
                    position = 1
                    entry_price = price * (1 + si.slippage)  # 滑点
                    entry_idx = i
                elif short_entries[i]:
                    position = -1
                    entry_price = price * (1 - si.slippage)  # 滑点
                    entry_idx = i

            # 记录权益（含未实现盈亏）
            if position == 1:
                unrealized = (price - entry_price) / entry_price
            elif position == -1:
                unrealized = (entry_price - price) / entry_price
            else:
                unrealized = 0.0

            equity[i] = cash * (1 + unrealized)

        # 如果最后还有持仓，在最后一天平仓
        if position != 0:
            price = prices[-1]
            pnl = self._calc_pnl(position, entry_price, price, si.fees, si.slippage)
            cash *= 1 + pnl
            trades.append(TradeRecord(
                entry_date=si.price_close.index[entry_idx],
                exit_date=si.price_close.index[-1],
                direction="long" if position == 1 else "short",
                entry_price=entry_price,
                exit_price=price,
                pnl_pct=pnl,
                hold_days=n - 1 - entry_idx,
                exit_reason="end_of_data",
            ))

        equity_series = pd.Series(equity, index=si.price_close.index, name="equity")
        daily_ret = equity_series.pct_change().fillna(0)

        result = BacktestResult(
            equity_curve=equity_series,
            daily_returns=daily_ret,
            trades=trades,
            signal_input=si,
        )

        logger.info(
            f"BacktestEngine | {result.total_trades} trades | "
            f"final equity: {equity_series.iloc[-1]:,.0f}"
        )

        return result

    @staticmethod
    def _calc_pnl(
        direction: int,
        entry_price: float,
        exit_price: float,
        fees: float,
        slippage: float,
    ) -> float:
        """计算单笔收益率（含费用和滑点）"""
        if direction == 1:
            gross_ret = (exit_price - entry_price) / entry_price
        else:
            gross_ret = (entry_price - exit_price) / entry_price
        # 双边费用 + 滑点
        total_cost = 2 * fees + 2 * slippage
        return gross_ret - total_cost
