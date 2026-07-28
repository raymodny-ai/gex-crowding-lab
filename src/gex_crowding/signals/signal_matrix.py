"""
二维信号矩阵 — Gamma Regime × Crowding Score

输出四种市场状态 + 对应交易方向：
  - SHORT_SIGNAL   : 情绪顶 + 负 Gamma（做空机会）
  - LONG_SIGNAL    : 情绪底 + 负 Gamma（做多机会）
  - VOLATILITY_ONLY: 负 Gamma + 中性情绪（跨式 / 降仓）
  - MEAN_REVERSION : 正 Gamma（Iron Condor / 卖权）

双模式设计（同时回测比较）：
  contrarian  : 情绪底+负Gamma → LONG（反转叙事：踩踏后反转）
  trend_safe  : 情绪底+负Gamma → WAIT，仅 flip_cross_up 后才转 LONG（保守叙事：防止踩踏中继）
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

import pandas as pd
from loguru import logger

from gex_crowding.config import (
    CROWDING_HIGH_THRESHOLD,
    CROWDING_LOW_THRESHOLD,
)
from gex_crowding.signals.gamma_flip import GammaFlipResult


class SignalMode(str, Enum):
    CONTRARIAN = "contrarian"
    TREND_SAFE = "trend_safe"


# 标准化信号标签
SHORT_SIGNAL = "SHORT_SIGNAL"
LONG_SIGNAL = "LONG_SIGNAL"
VOLATILITY_ONLY = "VOLATILITY_ONLY"
MEAN_REVERSION = "MEAN_REVERSION"
NEUTRAL = "NEUTRAL"  # 无信号


class SignalMatrix:
    """
    信号矩阵生成器

    Parameters
    ----------
    mode : contrarian / trend_safe
    crowding_high : 看多拥挤阈值（默认 80）
    crowding_low  : 看空拥挤阈值（默认 20）
    """

    def __init__(
        self,
        mode: SignalMode = SignalMode.CONTRARIAN,
        crowding_high: float = CROWDING_HIGH_THRESHOLD,
        crowding_low: float = CROWDING_LOW_THRESHOLD,
    ):
        self.mode = mode
        self.crowding_high = crowding_high
        self.crowding_low = crowding_low

    def generate(
        self,
        gamma_result: GammaFlipResult,
        crowding_score: pd.Series,
    ) -> pd.DataFrame:
        """
        生成信号序列

        Parameters
        ----------
        gamma_result : GammaFlipResult 来自 GammaFlipAnalyzer.analyze()
        crowding_score : pd.Series 拥挤度分数 0-100（index = date）

        Returns
        -------
        DataFrame with columns:
          - signal          : SHORT_SIGNAL / LONG_SIGNAL / VOLATILITY_ONLY / MEAN_REVERSION / NEUTRAL
          - regime_state    : positive / negative / neutral
          - crowding_score  : float
          - flip_cross_down : bool
          - flip_cross_up   : bool
          - neg_gex_streak  : int
        """
        # 对齐索引
        regime = gamma_result.regime_state
        flip_down = gamma_result.flip_cross_down
        flip_up = gamma_result.flip_cross_up
        neg_streak = gamma_result.neg_gex_streak

        # 对齐 crowding_score 到 regime 索引
        cs = crowding_score.reindex(regime.index).ffill()

        # 构建基础信号
        signal = pd.Series(NEUTRAL, index=regime.index, dtype=object)

        # ── 正 Gamma 区间 → MEAN_REVERSION ──────────────────
        signal[regime == "positive"] = MEAN_REVERSION

        # ── 负 Gamma 区间：根据情绪极值细分 ─────────────────
        neg_mask = regime == "negative"
        high_crowd = cs >= self.crowding_high  # 看多拥挤
        low_crowd = cs <= self.crowding_low    # 看空拥挤
        mid_crowd = ~high_crowd & ~low_crowd   # 中性情绪

        # 情绪顶 + 负 Gamma → SHORT（两种模式相同）
        signal[neg_mask & high_crowd] = SHORT_SIGNAL

        # 中性情绪 + 负 Gamma → VOLATILITY_ONLY
        signal[neg_mask & mid_crowd] = VOLATILITY_ONLY

        # ── 情绪底 + 负 Gamma：双模式差异 ───────────────────
        if self.mode == SignalMode.CONTRARIAN:
            # contrarian: 情绪底 + 负 Gamma → 直接 LONG（反转叙事）
            signal[neg_mask & low_crowd] = LONG_SIGNAL
        else:
            # trend_safe: 情绪底 + 负 Gamma → 等待 flip_cross_up
            # 只在 flip_cross_up 事件发生后，且 regime 刚转为非负时才 LONG
            # 具体逻辑：在情绪底+负Gamma 期间保持 VOLATILITY_ONLY
            # flip_cross_up 发生后的若干天内若 crowding 仍低 → LONG
            signal[neg_mask & low_crowd] = VOLATILITY_ONLY

        # trend_safe 模式下：flip_cross_up 后的窗口期内允许 LONG
        if self.mode == SignalMode.TREND_SAFE:
            # 在 flip_cross_up 事件后 3 天内，如果 crowding 仍然 < low，触发 LONG
            flip_up_dates = flip_up[flip_up].index
            for fd in flip_up_dates:
                # 获取 flip_up 后 3 个交易日的索引
                idx_pos = regime.index.get_loc(fd)
                window_end = min(idx_pos + 4, len(regime.index))
                for i in range(idx_pos, window_end):
                    if i < len(cs) and cs.iloc[i] <= self.crowding_low:
                        signal.iloc[i] = LONG_SIGNAL

        result_df = pd.DataFrame(
            {
                "signal": signal,
                "regime_state": regime,
                "crowding_score": cs,
                "flip_cross_down": flip_down,
                "flip_cross_up": flip_up,
                "neg_gex_streak": neg_streak,
            },
            index=regime.index,
        )

        # 统计
        signal_counts = signal.value_counts().to_dict()
        logger.info(
            f"SignalMatrix(mode={self.mode.value}) | "
            + " | ".join(f"{k}:{v}" for k, v in signal_counts.items())
        )

        return result_df


def generate_both_modes(
    gamma_result: GammaFlipResult,
    crowding_score: pd.Series,
) -> dict[str, pd.DataFrame]:
    """
    同时生成两种模式的信号矩阵，返回 {'contrarian': df, 'trend_safe': df}
    """
    result = {}
    for mode in SignalMode:
        matrix = SignalMatrix(mode=mode)
        result[mode.value] = matrix.generate(gamma_result, crowding_score)
    return result
