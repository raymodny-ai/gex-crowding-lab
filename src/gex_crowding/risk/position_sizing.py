"""
仓位管理模块 — Vol-Targeting + Kelly 双重保守

提供两种仓位计算方法：
  1. VolTargetSizer : 目标波动率仓位（vol_target / realized_vol）
  2. KellySizer     : Fractional Kelly（含三道保护机制）

最终仓位取 min(vol_weight, kelly_f)，双重保守。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import (
    KELLY_FALLBACK,
    KELLY_FRACTION,
    KELLY_LOOKBACK,
    KELLY_MAX,
    KELLY_MIN_TRADES,
    KELLY_SHRINKAGE_LOOKBACK,
    POSITION_MAX,
    POSITION_MIN,
    VOL_LOOKBACK,
    VOL_TARGET_ANNUAL,
)


@dataclass
class PositionSizingResult:
    """仓位计算结果"""
    target_weight: float  # 建议仓位权重 [0, 1]
    method: str  # "vol_target" / "kelly" / "min" / "fallback"
    vol_weight: Optional[float] = None
    kelly_weight: Optional[float] = None
    raw_kelly: Optional[float] = None  # 未裁剪的原始 Kelly f*
    kelly_protection: Optional[str] = None  # 保护机制说明


class VolTargetSizer:
    """
    目标波动率仓位计算器
    
    核心公式：
      position_weight = vol_target / realized_vol
    
    仓位裁剪：
      clip(position_weight, POSITION_MIN, POSITION_MAX)
    
    负 Gamma 修正：
      当 regime_state == "negative" 时，额外乘以 neg_gamma_scale（默认 0.7）
    """
    
    def __init__(
        self,
        vol_target: float = VOL_TARGET_ANNUAL,
        vol_lookback: int = VOL_LOOKBACK,
        position_min: float = POSITION_MIN,
        position_max: float = POSITION_MAX,
        neg_gamma_scale: float = 0.7,
    ):
        self.vol_target = vol_target
        self.vol_lookback = vol_lookback
        self.position_min = position_min
        self.position_max = position_max
        self.neg_gamma_scale = neg_gamma_scale
    
    def get_weight(
        self,
        realized_vol: float,
        regime_state: str = "positive",
    ) -> PositionSizingResult:
        """
        计算目标仓位权重
        
        Parameters
        ----------
        realized_vol : 年化已实现波动率（如 0.15 = 15%）
        regime_state : "positive" / "negative" / "neutral"
        
        Returns
        -------
        PositionSizingResult
        """
        if realized_vol <= 0 or np.isnan(realized_vol):
            # 波动率无效时，使用最小仓位
            weight = self.position_min
            return PositionSizingResult(
                target_weight=weight,
                method="fallback",
                vol_weight=weight,
            )
        
        # 基础仓位 = vol_target / realized_vol
        raw_weight = self.vol_target / realized_vol
        
        # 负 Gamma 修正
        if regime_state == "negative":
            raw_weight *= self.neg_gamma_scale
        
        # 裁剪到 [min, max]
        weight = np.clip(raw_weight, self.position_min, self.position_max)
        
        return PositionSizingResult(
            target_weight=float(weight),
            method="vol_target",
            vol_weight=float(weight),
        )


class KellySizer:
    """
    Fractional Kelly 仓位计算器（含三道保护机制）
    
    Full Kelly 公式：
      f* = (win_rate × win_loss_ratio - (1 - win_rate)) / win_loss_ratio
    
    三道保护机制：
      1. 最小样本门槛：交易笔数 < KELLY_MIN_TRADES 时，fallback 到 vol_targeting
      2. 贝叶斯收缩：30-100 笔之间，Kelly 输出向 0 线性收缩
      3. 负 Kelly 归零：f* < 0 时直接置 0
    
    分桶计算：
      按信号类型分桶（如 negative_gamma_short、positive_gamma_mean_reversion），
      避免不同胜率结构混合导致失真。
    
    Fractional Kelly：
      f = f* × KELLY_FRACTION（默认 0.5 = Half-Kelly）
    
    安全上限：
      min(f, KELLY_MAX) ≤ 25%
    
    负 Gamma 调整：
      负 Gamma 期间自动切换到 Quarter-Kelly
    """
    
    def __init__(
        self,
        kelly_fraction: float = KELLY_FRACTION,
        kelly_lookback: int = KELLY_LOOKBACK,
        kelly_max: float = KELLY_MAX,
        kelly_min_trades: int = KELLY_MIN_TRADES,
        kelly_shrinkage_lookback: int = KELLY_SHRINKAGE_LOOKBACK,
        kelly_fallback: str = KELLY_FALLBACK,
    ):
        self.kelly_fraction = kelly_fraction
        self.kelly_lookback = kelly_lookback
        self.kelly_max = kelly_max
        self.kelly_min_trades = kelly_min_trades
        self.kelly_shrinkage_lookback = kelly_shrinkage_lookback
        self.kelly_fallback = kelly_fallback
    
    def get_weight(
        self,
        trades: list,
        regime_state: str = "positive",
        signal_bucket: Optional[str] = None,
        fallback_weight: Optional[float] = None,
    ) -> PositionSizingResult:
        """
        计算 Kelly 仓位权重
        
        Parameters
        ----------
        trades : 历史交易记录列表（TradeRecord 对象）
        regime_state : "positive" / "negative" / "neutral"
        signal_bucket : 信号分桶标签（可选，用于分桶计算）
        fallback_weight : 当 Kelly 不可用时的 fallback 仓位（通常来自 VolTargetSizer）
        
        Returns
        -------
        PositionSizingResult
        """
        # 过滤最近 kelly_lookback 笔交易
        recent_trades = trades[-self.kelly_lookback:] if trades else []
        
        # 如果指定了 signal_bucket，按桶过滤
        if signal_bucket is not None:
            recent_trades = [
                t for t in recent_trades
                if hasattr(t, 'signal_bucket') and t.signal_bucket == signal_bucket
            ]
        
        n_trades = len(recent_trades)
        
        # 保护 1：最小样本门槛
        if n_trades < self.kelly_min_trades:
            protection = f"min_trades_guard: n={n_trades} < {self.kelly_min_trades}"
            if self.kelly_fallback == "vol_target" and fallback_weight is not None:
                return PositionSizingResult(
                    target_weight=fallback_weight,
                    method="fallback",
                    kelly_weight=fallback_weight,
                    raw_kelly=None,
                    kelly_protection=protection,
                )
            else:
                # 无 fallback，使用最小仓位
                return PositionSizingResult(
                    target_weight=POSITION_MIN,
                    method="fallback",
                    kelly_weight=POSITION_MIN,
                    raw_kelly=None,
                    kelly_protection=protection,
                )
        
        # 计算胜率和盈亏比
        pnls = [t.pnl_pct for t in recent_trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        
        if not wins or not losses:
            # 无胜或无负，无法计算 Kelly
            protection = "no_wins_or_losses"
            if fallback_weight is not None:
                return PositionSizingResult(
                    target_weight=fallback_weight,
                    method="fallback",
                    kelly_weight=fallback_weight,
                    raw_kelly=None,
                    kelly_protection=protection,
                )
            return PositionSizingResult(
                target_weight=POSITION_MIN,
                method="fallback",
                kelly_weight=POSITION_MIN,
                raw_kelly=None,
                kelly_protection=protection,
            )
        
        win_rate = len(wins) / len(pnls)
        avg_win = np.mean(wins)
        avg_loss = abs(np.mean(losses))
        win_loss_ratio = avg_win / avg_loss if avg_loss > 0 else 1.0
        
        # Full Kelly 公式
        f_star = (win_rate * win_loss_ratio - (1 - win_rate)) / win_loss_ratio
        
        # 保护 3：负 Kelly 归零
        if f_star < 0:
            protection = f"negative_kelly_clamped: f*={f_star:.4f} -> 0"
            return PositionSizingResult(
                target_weight=0.0,
                method="kelly",
                kelly_weight=0.0,
                raw_kelly=float(f_star),
                kelly_protection=protection,
            )
        
        # Fractional Kelly
        f = f_star * self.kelly_fraction
        
        # 负 Gamma 调整：切换到 Quarter-Kelly
        if regime_state == "negative":
            f = f_star * 0.25  # Quarter-Kelly
        
        # 保护 2：贝叶斯收缩（30-100 笔之间）
        protection = None
        if n_trades < self.kelly_shrinkage_lookback:
            shrink_factor = (n_trades - self.kelly_min_trades) / (
                self.kelly_shrinkage_lookback - self.kelly_min_trades
            )
            f_shrunk = f * shrink_factor
            protection = f"bayesian_shrinkage: n={n_trades}, factor={shrink_factor:.3f}"
            f = f_shrunk
        
        # 安全上限
        f = min(f, self.kelly_max)
        
        return PositionSizingResult(
            target_weight=float(f),
            method="kelly",
            kelly_weight=float(f),
            raw_kelly=float(f_star),
            kelly_protection=protection,
        )


def compute_combined_weight(
    vol_sizer: VolTargetSizer,
    kelly_sizer: KellySizer,
    realized_vol: float,
    trades: list,
    regime_state: str = "positive",
    signal_bucket: Optional[str] = None,
) -> PositionSizingResult:
    """
    组合 VolTarget 和 Kelly 的仓位权重（双重保守取 min）
    
    Parameters
    ----------
    vol_sizer : VolTargetSizer 实例
    kelly_sizer : KellySizer 实例
    realized_vol : 年化已实现波动率
    trades : 历史交易记录
    regime_state : Gamma regime 状态
    signal_bucket : 信号分桶标签（可选）
    
    Returns
    -------
    PositionSizingResult（method="min"）
    """
    # 先计算 VolTarget 仓位
    vol_result = vol_sizer.get_weight(realized_vol, regime_state)
    
    # 再计算 Kelly 仓位（传入 vol_weight 作为 fallback）
    kelly_result = kelly_sizer.get_weight(
        trades,
        regime_state,
        signal_bucket,
        fallback_weight=vol_result.target_weight,
    )
    
    # 双重保守取 min
    combined = min(vol_result.target_weight, kelly_result.target_weight)
    
    return PositionSizingResult(
        target_weight=combined,
        method="min",
        vol_weight=vol_result.target_weight,
        kelly_weight=kelly_result.target_weight,
        raw_kelly=kelly_result.raw_kelly,
        kelly_protection=kelly_result.kelly_protection,
    )
