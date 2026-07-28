"""
拥挤度合成分数计算模块 (Crowding Score)

将三路情绪指标（NAAIM、AAII、PCR）合成为单一 0-100 的拥挤度分数。

合成逻辑：
1. NAAIM Exposure Index → 标准化到 0-100（-200%=0, 0%=50, +200%=100）
2. AAII Bull-Bear Spread → 滚动百分位排名（窗口=52周）
3. PCR Volume → 反向标准化（高PCR=看空→低分，低PCR=看多→高分）
4. 加权合成：NAAIM(35%) + AAII(35%) + PCR(30%)

分数解读：
- >80：看多拥挤（情绪顶部，配合负 GEX 可考虑做空）
- <20：看空拥挤（情绪底部，配合负 GEX 可考虑做多）
- 20-80：中性情绪
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import CROWDING_HIGH_THRESHOLD, CROWDING_LOW_THRESHOLD


class CrowdingScoreCalculator:
    """拥挤度合成分数计算器"""

    # 默认权重
    DEFAULT_WEIGHTS = {
        "naaim": 0.35,
        "aaii": 0.35,
        "pcr": 0.30,
    }

    # NAAIM 范围参数（-200 到 +200）
    NAAIM_MIN = -200.0
    NAAIM_MAX = 200.0

    # PCR 正常范围（用于标准化）
    PCR_NORMAL_LOW = 0.5
    PCR_NORMAL_HIGH = 1.3

    # AAII 滚动百分位窗口（52周 ≈ 252 交易日）
    AAII_ROLLING_WINDOW = 252

    def __init__(self, weights: Optional[dict] = None):
        self.weights = weights or self.DEFAULT_WEIGHTS
        assert abs(sum(self.weights.values()) - 1.0) < 0.01, "Weights must sum to 1.0"

    def compute(
        self,
        naaim_daily: pd.DataFrame,
        aaii_daily: pd.DataFrame,
        pcr_daily: pd.DataFrame,
    ) -> pd.DataFrame:
        """
        合成拥挤度分数。

        Parameters
        ----------
        naaim_daily : columns=[trade_date, naaim_raw]
        aaii_daily  : columns=[trade_date, aaii_bull, aaii_bear, aaii_bull_bear_spread]
        pcr_daily   : columns=[trade_date, pcr_volume]

        Returns
        -------
        DataFrame with columns:
            trade_date, naaim_score, aaii_score, pcr_score, crowding_score
        """
        # 以交易日为键合并
        merged = self._merge_on_date(naaim_daily, aaii_daily, pcr_daily)

        if merged.empty:
            logger.warning("No overlapping dates for crowding score computation")
            return pd.DataFrame(columns=[
                "trade_date", "naaim_score", "aaii_score", "pcr_score", "crowding_score"
            ])

        # 1. NAAIM 标准化 → 0-100
        merged["naaim_score"] = self._normalize_naaim(merged["naaim_raw"])

        # 2. AAII Bull-Bear Spread → 滚动百分位
        merged["aaii_score"] = self._normalize_aaii(merged["aaii_bull_bear_spread"])

        # 3. PCR → 反向标准化
        merged["pcr_score"] = self._normalize_pcr(merged["pcr_volume"])

        # 4. 加权合成
        merged["crowding_score"] = (
            merged["naaim_score"].fillna(50) * self.weights["naaim"]
            + merged["aaii_score"].fillna(50) * self.weights["aaii"]
            + merged["pcr_score"].fillna(50) * self.weights["pcr"]
        )

        # 确保分数在 0-100 之间
        merged["crowding_score"] = merged["crowding_score"].clip(0, 100)

        logger.info(
            f"Crowding Score computed: {len(merged)} rows, "
            f"latest={merged['crowding_score'].iloc[-1]:.1f}"
        )

        return merged[
            ["trade_date", "naaim_score", "aaii_score", "pcr_score", "crowding_score"]
        ]

    def classify(self, score: float) -> str:
        """
        根据拥挤度分数分类市场情绪状态。

        Returns: "bullish_crowded" / "bearish_crowded" / "neutral"
        """
        if score > CROWDING_HIGH_THRESHOLD:
            return "bullish_crowded"
        elif score < CROWDING_LOW_THRESHOLD:
            return "bearish_crowded"
        else:
            return "neutral"

    def _normalize_naaim(self, raw: pd.Series) -> pd.Series:
        """NAAIM: 线性映射 -200→0, 0→50, +200→100"""
        normalized = ((raw - self.NAAIM_MIN) / (self.NAAIM_MAX - self.NAAIM_MIN)) * 100
        return normalized.clip(0, 100)

    def _normalize_aaii(self, spread: pd.Series) -> pd.Series:
        """AAII Bull-Bear Spread: 滚动百分位排名"""
        ranked = spread.rolling(
            window=self.AAII_ROLLING_WINDOW, min_periods=52
        ).apply(
            lambda x: pd.Series(x).rank(pct=True).iloc[-1] * 100,
            raw=False,
        )
        return ranked.clip(0, 100)

    def _normalize_pcr(self, pcr: pd.Series) -> pd.Series:
        """
        PCR: 反向标准化。
        低 PCR = 看多情绪（高分），高 PCR = 看空情绪（低分）。
        """
        # 线性映射: PCR_LOW→100(极度看多), PCR_HIGH→0(极度看空)
        normalized = 100 - (
            (pcr - self.PCR_NORMAL_LOW) / (self.PCR_NORMAL_HIGH - self.PCR_NORMAL_LOW) * 100
        )
        return normalized.clip(0, 100)

    def _merge_on_date(
        self,
        naaim: pd.DataFrame,
        aaii: pd.DataFrame,
        pcr: pd.DataFrame,
    ) -> pd.DataFrame:
        """以 trade_date 为键合并三路数据（outer join + ffill）"""
        frames = []

        if not naaim.empty:
            naaim_cols = ["trade_date"]
            for c in ["naaim_raw", "crowding_source_date"]:
                if c in naaim.columns:
                    naaim_cols.append(c)
            frames.append(naaim[naaim_cols])

        if not aaii.empty:
            aaii_cols = ["trade_date"]
            for c in ["aaii_bull", "aaii_bear", "aaii_bull_bear_spread"]:
                if c in aaii.columns:
                    aaii_cols.append(c)
            frames.append(aaii[aaii_cols])

        if not pcr.empty:
            pcr_cols = ["trade_date"]
            for c in ["pcr_volume", "pcr_oi"]:
                if c in pcr.columns:
                    pcr_cols.append(c)
            frames.append(pcr[pcr_cols])

        if not frames:
            return pd.DataFrame()

        merged = frames[0]
        for df in frames[1:]:
            merged = pd.merge(merged, df, on="trade_date", how="outer")

        merged = merged.sort_values("trade_date").ffill().reset_index(drop=True)
        return merged

    def get_signal_summary(self, crowding_df: pd.DataFrame) -> dict:
        """
        获取最新拥挤度信号摘要。

        Returns
        -------
        dict with: score, classification, components, date
        """
        if crowding_df.empty:
            return {"score": None, "classification": "no_data"}

        latest = crowding_df.iloc[-1]
        score = float(latest["crowding_score"])

        return {
            "date": latest["trade_date"],
            "score": round(score, 1),
            "classification": self.classify(score),
            "naaim_score": round(float(latest.get("naaim_score", 50)), 1),
            "aaii_score": round(float(latest.get("aaii_score", 50)), 1),
            "pcr_score": round(float(latest.get("pcr_score", 50)), 1),
            "thresholds": {
                "high": CROWDING_HIGH_THRESHOLD,
                "low": CROWDING_LOW_THRESHOLD,
            },
        }
