"""
Gamma Flip 三层判定引擎

输出三个维度：
  1. regime_state    — positive / negative / neutral
                       用于持仓管理与仓位计算
  2. flip_events     — flip_cross_down / flip_cross_up（布尔事件列）
                       用于 entry 触发信号
  3. neg_gex_streak  — 连续负值天数（整数列）
                       用于过滤假信号与强度判断

判定规则：
  - neutral:  |net_gex / spot| < GAMMA_NEUTRAL_BAND_PCT（默认 ±2%）
  - negative: Net GEX < 0 连续 >= N 日（N = GAMMA_FLIP_CONSECUTIVE_DAYS）
  - positive: Net GEX >= 0 连续 >= N 日
  - flip_cross_down: 前一日 regime != negative 且当日 regime == negative
  - flip_cross_up:   前一日 regime == negative 且当日 regime != negative
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import (
    GAMMA_FLIP_CONSECUTIVE_DAYS,
    GAMMA_NEUTRAL_BAND_PCT,
)


@dataclass
class GammaFlipResult:
    """Gamma Flip 分析结果"""

    # 与输入 Series 同索引
    regime_state: pd.Series       # positive / negative / neutral
    flip_cross_down: pd.Series    # bool
    flip_cross_up: pd.Series      # bool
    neg_gex_streak: pd.Series     # int 连续负值天数
    pos_gex_streak: pd.Series     # int 连续正值天数
    net_gex: pd.Series            # 原始 Net GEX
    spot_price: pd.Series         # 原始 spot（可选）

    @property
    def negative_days(self) -> int:
        return int((self.regime_state == "negative").sum())

    @property
    def flip_down_count(self) -> int:
        return int(self.flip_cross_down.sum())

    @property
    def flip_up_count(self) -> int:
        return int(self.flip_cross_up.sum())

    def summary(self) -> dict:
        return {
            "total_days": len(self.regime_state),
            "negative_days": self.negative_days,
            "positive_days": int((self.regime_state == "positive").sum()),
            "neutral_days": int((self.regime_state == "neutral").sum()),
            "flip_cross_down_events": self.flip_down_count,
            "flip_cross_up_events": self.flip_up_count,
            "max_neg_streak": int(self.neg_gex_streak.max()),
            "max_pos_streak": int(self.pos_gex_streak.max()),
        }


class GammaFlipAnalyzer:
    """
    Gamma Flip 三层判定器

    Parameters
    ----------
    consecutive_days : 连续 N 日才判定 regime 切换，默认读 config
    neutral_band_pct : |net_gex/spot| 小于此比例视为 neutral，默认读 config
    """

    def __init__(
        self,
        consecutive_days: int = GAMMA_FLIP_CONSECUTIVE_DAYS,
        neutral_band_pct: float = GAMMA_NEUTRAL_BAND_PCT,
    ):
        self.consecutive_days = consecutive_days
        self.neutral_band_pct = neutral_band_pct

    def analyze(
        self,
        net_gex: pd.Series,
        spot_price: Optional[pd.Series] = None,
    ) -> GammaFlipResult:
        """
        Parameters
        ----------
        net_gex    : pd.Series  每日 Net GEX 值（index = date）
        spot_price : pd.Series  每日标的价格（用于 neutral band 归一化）
        """
        if net_gex.isna().any():
            logger.warning(
                f"net_gex contains {net_gex.isna().sum()} NaN values; "
                "forward-filling before analysis"
            )
            net_gex = net_gex.ffill()

        # ── Step 1: 基础方向判断 ──────────────────────────────
        # 使用 neutral band 归一化（如果有 spot）
        if spot_price is not None and not spot_price.empty:
            aligned_spot = spot_price.reindex(net_gex.index).ffill()
            normalized = net_gex / aligned_spot.clip(lower=1.0)
        else:
            normalized = net_gex

        # 原始方向（不考虑连续性）
        raw_dir = pd.Series("neutral", index=net_gex.index)
        raw_dir[normalized < -self.neutral_band_pct] = "negative"
        raw_dir[normalized > self.neutral_band_pct] = "positive"

        # ── Step 2: 连续 N 日确认（确认后才切换 regime）────────
        regime_state = self._apply_consecutive_filter(raw_dir)

        # ── Step 3: 连续天数 streak 计算 ──────────────────────
        neg_streak = self._calc_streak(net_gex < 0)
        pos_streak = self._calc_streak(net_gex > 0)

        # ── Step 4: flip 事件检测 ─────────────────────────────
        prev_regime = regime_state.shift(1).fillna("neutral")
        flip_cross_down = (prev_regime != "negative") & (regime_state == "negative")
        flip_cross_up = (prev_regime == "negative") & (regime_state != "negative")

        result = GammaFlipResult(
            regime_state=regime_state,
            flip_cross_down=flip_cross_down,
            flip_cross_up=flip_cross_up,
            neg_gex_streak=neg_streak,
            pos_gex_streak=pos_streak,
            net_gex=net_gex,
            spot_price=spot_price if spot_price is not None else pd.Series(dtype=float),
        )

        logger.info(
            f"GammaFlipAnalyzer | N={self.consecutive_days} | "
            f"neg_days={result.negative_days} | "
            f"flip_down={result.flip_down_count} | flip_up={result.flip_up_count}"
        )
        return result

    def _apply_consecutive_filter(self, raw_dir: pd.Series) -> pd.Series:
        """
        只有连续 >= N 天同方向后才确认 regime 切换，
        否则延续上一个已确认 regime。
        """
        n = self.consecutive_days
        confirmed = pd.Series("neutral", index=raw_dir.index, dtype=object)

        # 计算同方向连续天数
        streak_neg = self._calc_streak(raw_dir == "negative")
        streak_pos = self._calc_streak(raw_dir == "positive")

        # 连续 >= N 天负 → negative
        confirmed[streak_neg >= n] = "negative"
        # 连续 >= N 天正 → positive
        confirmed[streak_pos >= n] = "positive"
        # 其余保持 neutral

        # 前向填充：在 regime 未切换时延续上一个状态
        # 但只在"连续未达标"时延续，不能覆盖新信号
        last_confirmed = "neutral"
        result = []
        for i, (raw, s_neg, s_pos) in enumerate(
            zip(raw_dir.values, streak_neg.values, streak_pos.values)
        ):
            if s_neg >= n:
                last_confirmed = "negative"
            elif s_pos >= n:
                last_confirmed = "positive"
            # 当 raw 方向与 last_confirmed 矛盾时，重置为 neutral 过渡
            if last_confirmed == "negative" and raw == "positive" and s_pos < n:
                result.append("neutral")
            elif last_confirmed == "positive" and raw == "negative" and s_neg < n:
                result.append("neutral")
            else:
                result.append(last_confirmed)

        return pd.Series(result, index=raw_dir.index, dtype=object)

    @staticmethod
    def _calc_streak(condition: pd.Series) -> pd.Series:
        """计算布尔条件连续为 True 的天数（从当前向前）"""
        streak = pd.Series(0, index=condition.index, dtype=int)
        count = 0
        for i, val in enumerate(condition.values):
            count = count + 1 if val else 0
            streak.iloc[i] = count
        return streak
