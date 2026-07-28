"""
止损管理模块 — 两层优先级架构（账户层 > 持仓层）

持仓层止损优先级（仅当账户层未冻结时执行）：
  ① 负 Gamma 硬止损（参数曲线：streak 1-2 → 3.0%、3-4 → 2.4%、≥5 → 1.8%）
  ② ATR 止损（14日ATR × 2.0）
  ③ 固定百分比止损（5%）
  ④ 信号反转止损
  ⑤ 最大持有期（20日）
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import (
    BACKTEST_ATR_MULT,
    BACKTEST_ATR_PERIOD,
    BACKTEST_MAX_HOLD_DAYS,
    BACKTEST_SL_STOP,
    NEG_GAMMA_HARD_SL,
    NEG_GAMMA_SL_STREAK_CURVE,
)


@dataclass
class StopLossResult:
    """止损判定结果"""
    should_exit: bool
    exit_reason: Optional[str] = None  # "neg_gamma_hard_sl" / "atr_stop" / "sl_stop" / "signal" / "max_hold"
    effective_sl: Optional[float] = None  # 有效止损距离
    details: Optional[str] = None


class RegimeAwareStopManager:
    """
    Regime-aware 止损管理器
    
    在持仓层按优先级检查止损条件：
      ① 负 Gamma 硬止损（参数曲线）
      ② ATR 止损
      ③ 固定百分比止损
      ④ 信号反转止损
      ⑤ 最大持有期
    
    参数曲线止损（替代固定倍数跳变）：
      streak 1-2 → 3.0%
      streak 3-4 → 2.4%
      streak ≥ 5 → 1.8%
      中间值线性插值
    """
    
    def __init__(
        self,
        neg_gamma_hard_sl: float = NEG_GAMMA_HARD_SL,
        sl_streak_curve: Optional[dict] = None,
        sl_stop: float = BACKTEST_SL_STOP,
        atr_period: int = BACKTEST_ATR_PERIOD,
        atr_mult: float = BACKTEST_ATR_MULT,
        max_hold_days: int = BACKTEST_MAX_HOLD_DAYS,
    ):
        self.neg_gamma_hard_sl = neg_gamma_hard_sl
        self.sl_streak_curve = sl_streak_curve or NEG_GAMMA_SL_STREAK_CURVE
        self.sl_stop = sl_stop
        self.atr_period = atr_period
        self.atr_mult = atr_mult
        self.max_hold_days = max_hold_days
    
    def get_effective_sl(
        self,
        regime_state: str,
        neg_gex_streak: int,
    ) -> float:
        """
        获取当前有效止损距离
        
        Parameters
        ----------
        regime_state : "positive" / "negative" / "neutral"
        neg_gex_streak : 连续负 GEX 天数
        
        Returns
        -------
        float : 有效止损距离（正值，如 0.03 = 3%）
        """
        if regime_state != "negative":
            # 非负 Gamma 环境，使用普通止损
            return self.sl_stop
        
        # 负 Gamma 环境，使用参数曲线
        return self._interpolate_streak_curve(neg_gex_streak)
    
    def _interpolate_streak_curve(self, streak: int) -> float:
        """
        线性插值获取止损距离
        
        参数曲线示例：{1: 0.03, 3: 0.024, 5: 0.018}
        streak=2 → 插值为 0.027
        """
        if not self.sl_streak_curve:
            return self.neg_gamma_hard_sl
        
        # 排序关键点
        sorted_points = sorted(self.sl_streak_curve.items())
        
        # 小于最小 streak，使用最小值
        if streak <= sorted_points[0][0]:
            return sorted_points[0][1]
        
        # 大于最大 streak，使用最大值
        if streak >= sorted_points[-1][0]:
            return sorted_points[-1][1]
        
        # 线性插值
        for i in range(len(sorted_points) - 1):
            s1, v1 = sorted_points[i]
            s2, v2 = sorted_points[i + 1]
            if s1 <= streak <= s2:
                # 线性插值
                t = (streak - s1) / (s2 - s1)
                return v1 + t * (v2 - v1)
        
        return self.neg_gamma_hard_sl
    
    def check_stops(
        self,
        position: int,  # +1=long, -1=short, 0=flat
        entry_price: float,
        current_price: float,
        hold_days: int,
        atr: float,
        regime_state: str,
        neg_gex_streak: int,
        long_exits: bool = False,
        short_entries: bool = False,
        short_exits: bool = False,
        long_entries: bool = False,
    ) -> StopLossResult:
        """
        检查持仓层止损条件
        
        Parameters
        ----------
        position : 当前持仓方向（+1=long, -1=short, 0=flat）
        entry_price : 入场价格
        current_price : 当前价格
        hold_days : 持有天数
        atr : 当前 ATR 值
        regime_state : Gamma regime 状态
        neg_gex_streak : 连续负 GEX 天数
        long_exits, short_entries, ... : 信号反转标志
        
        Returns
        -------
        StopLossResult
        """
        if position == 0:
            return StopLossResult(should_exit=False)
        
        # 计算未实现盈亏百分比
        if position == 1:
            pnl_pct = (current_price - entry_price) / entry_price
        else:
            pnl_pct = (entry_price - current_price) / entry_price
        
        # ① 负 Gamma 硬止损（最高优先级）
        if regime_state == "negative":
            effective_sl = self.get_effective_sl(regime_state, neg_gex_streak)
            if pnl_pct <= -effective_sl:
                return StopLossResult(
                    should_exit=True,
                    exit_reason="neg_gamma_hard_sl",
                    effective_sl=effective_sl,
                    details=f"streak={neg_gex_streak}, sl={effective_sl:.3%}, pnl={pnl_pct:.3%}",
                )
        
        # ② ATR 止损
        if not np.isnan(atr) and atr > 0:
            atr_stop_distance = atr * self.atr_mult
            if position == 1 and current_price < entry_price - atr_stop_distance:
                return StopLossResult(
                    should_exit=True,
                    exit_reason="atr_stop",
                    effective_sl=atr_stop_distance / entry_price,
                    details=f"atr={atr:.4f}, mult={self.atr_mult}",
                )
            elif position == -1 and current_price > entry_price + atr_stop_distance:
                return StopLossResult(
                    should_exit=True,
                    exit_reason="atr_stop",
                    effective_sl=atr_stop_distance / entry_price,
                    details=f"atr={atr:.4f}, mult={self.atr_mult}",
                )
        
        # ③ 固定百分比止损
        if pnl_pct <= -self.sl_stop:
            return StopLossResult(
                should_exit=True,
                exit_reason="sl_stop",
                effective_sl=self.sl_stop,
                details=f"sl={self.sl_stop:.3%}, pnl={pnl_pct:.3%}",
            )
        
        # ④ 信号反转止损
        if position == 1 and (long_exits or short_entries):
            return StopLossResult(
                should_exit=True,
                exit_reason="signal",
                details="signal reversal (long exit or short entry)",
            )
        elif position == -1 and (short_exits or long_entries):
            return StopLossResult(
                should_exit=True,
                exit_reason="signal",
                details="signal reversal (short exit or long entry)",
            )
        
        # ⑤ 最大持有期
        if hold_days >= self.max_hold_days:
            return StopLossResult(
                should_exit=True,
                exit_reason="max_hold",
                details=f"hold_days={hold_days} >= {self.max_hold_days}",
            )
        
        # 未触发任何止损
        effective_sl = self.get_effective_sl(regime_state, neg_gex_streak)
        return StopLossResult(
            should_exit=False,
            effective_sl=effective_sl,
        )
