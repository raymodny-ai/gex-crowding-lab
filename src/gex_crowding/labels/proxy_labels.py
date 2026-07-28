"""
代理标签生成器 (Proxy Label Generator)

基于可观测的市场指标推断负 Gamma 环境，作为历史 GEX 数据的替代标签。

四个代理维度：
  1. VIX Jump        : VIX 日涨幅超过阈值 → 恐慌/隐波飙升
  2. RV Expansion    : 20 日已实现波动率超过滚动中位数 × 倍数
  3. Gap Down        : 跳空收益率（open - prev_close）低于阈值
  4. Volume Surge    : 成交量超过滚动分位 → 异常交易活跃

输出三列：
  - gex_label_proxy  : bool，代理推断的负 Gamma 日
  - proxy_score      : float [0, 1]，触发信号强度的几何平均
  - proxy_confidence : high / medium / low（触发维度数决定）

与 hard_labels.csv（人工标注）合并后可得到 hybrid 标签。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import (
    PROXY_GAP_DOWN_PCTL,
    PROXY_RV_EXPANSION_MULT,
    PROXY_VIX_JUMP_PCTL,
    PROXY_VOLUME_SURGE_PCTL,
)


@dataclass
class ProxyLabelResult:
    """代理标签结果"""

    gex_label_proxy: pd.Series     # bool
    proxy_score: pd.Series         # float [0, 1]
    proxy_confidence: pd.Series    # high / medium / low / none
    # 四个子维度（用于诊断）
    vix_jump: pd.Series            # bool
    rv_expansion: pd.Series        # bool
    gap_down: pd.Series            # bool
    volume_surge: pd.Series        # bool

    def summary(self) -> dict:
        return {
            "total_days": len(self.gex_label_proxy),
            "proxy_negative_days": int(self.gex_label_proxy.sum()),
            "proxy_ratio": float(self.gex_label_proxy.mean()),
            "high_confidence_days": int((self.proxy_confidence == "high").sum()),
            "medium_confidence_days": int((self.proxy_confidence == "medium").sum()),
            "low_confidence_days": int((self.proxy_confidence == "low").sum()),
            "vix_jump_days": int(self.vix_jump.sum()),
            "rv_expansion_days": int(self.rv_expansion.sum()),
            "gap_down_days": int(self.gap_down.sum()),
            "volume_surge_days": int(self.volume_surge.sum()),
        }


class ProxyLabelGenerator:
    """
    代理标签生成器

    Parameters
    ----------
    vix_jump_pctl       : VIX 日变化超过此分位才视为跳变（默认 80）
    rv_expansion_mult   : RV20 超过滚动中位数 × 此倍数视为扩张（默认 1.5）
    gap_down_pctl       : 跳空收益低于此分位视为下跌缺口（默认 10）
    volume_surge_pctl   : 成交量超过此分位视为量能冲击（默认 80）
    rv_window           : 已实现波动率窗口（默认 20）
    rolling_window      : 滚动分位数计算窗口（默认 252 个交易日）
    min_signals         : 至少触发几个信号才标记为 proxy negative（默认 2）
    """

    def __init__(
        self,
        vix_jump_pctl: int = PROXY_VIX_JUMP_PCTL,
        rv_expansion_mult: float = PROXY_RV_EXPANSION_MULT,
        gap_down_pctl: int = PROXY_GAP_DOWN_PCTL,
        volume_surge_pctl: int = PROXY_VOLUME_SURGE_PCTL,
        rv_window: int = 20,
        rolling_window: int = 252,
        min_signals: int = 2,
    ):
        self.vix_jump_pctl = vix_jump_pctl
        self.rv_expansion_mult = rv_expansion_mult
        self.gap_down_pctl = gap_down_pctl
        self.volume_surge_pctl = volume_surge_pctl
        self.rv_window = rv_window
        self.rolling_window = rolling_window
        self.min_signals = min_signals

    def generate(
        self,
        ohlcv: pd.DataFrame,
        vix: Optional[pd.Series] = None,
    ) -> ProxyLabelResult:
        """
        生成代理标签

        Parameters
        ----------
        ohlcv : DataFrame with columns [open, high, low, close, volume]
                index = DatetimeIndex
        vix   : pd.Series (可选) VIX 收盘价，index = DatetimeIndex
                如果为 None，则用 SPX/SPY 的隐含波动率估算（RV 替代）
        """
        idx = ohlcv.index

        # ── 1. VIX Jump ──────────────────────────────────────
        if vix is not None and not vix.empty:
            vix_aligned = vix.reindex(idx).ffill()
            vix_daily_ret = vix_aligned.pct_change()
            vix_jump_threshold = vix_daily_ret.rolling(
                self.rolling_window, min_periods=60
            ).quantile(self.vix_jump_pctl / 100)
            vix_jump = vix_daily_ret > vix_jump_threshold
        else:
            # 无 VIX 数据时，用 close 的日收益率绝对值作为替代
            close_ret = ohlcv["close"].pct_change().abs()
            vix_jump_threshold = close_ret.rolling(
                self.rolling_window, min_periods=60
            ).quantile(self.vix_jump_pctl / 100)
            vix_jump = close_ret > vix_jump_threshold

        vix_jump = vix_jump.fillna(False).astype(bool)

        # ── 2. RV Expansion ──────────────────────────────────
        daily_ret = ohlcv["close"].pct_change()
        rv20 = daily_ret.rolling(self.rv_window).std() * np.sqrt(252)
        rv_median = rv20.rolling(self.rolling_window, min_periods=60).median()
        rv_expansion = rv20 > (rv_median * self.rv_expansion_mult)
        rv_expansion = rv_expansion.fillna(False).astype(bool)

        # ── 3. Gap Down ──────────────────────────────────────
        gap_ret = ohlcv["open"] / ohlcv["close"].shift(1) - 1
        gap_threshold = gap_ret.rolling(
            self.rolling_window, min_periods=60
        ).quantile(self.gap_down_pctl / 100)
        gap_down = gap_ret < gap_threshold
        gap_down = gap_down.fillna(False).astype(bool)

        # ── 4. Volume Surge ──────────────────────────────────
        vol_threshold = ohlcv["volume"].rolling(
            self.rolling_window, min_periods=60
        ).quantile(self.volume_surge_pctl / 100)
        volume_surge = ohlcv["volume"] > vol_threshold
        volume_surge = volume_surge.fillna(False).astype(bool)

        # ── 5. 综合得分与置信度 ──────────────────────────────
        # 信号触发数（0-4）
        signal_count = (
            vix_jump.astype(int)
            + rv_expansion.astype(int)
            + gap_down.astype(int)
            + volume_surge.astype(int)
        )

        # proxy score：几何平均（避免单一强信号主导）
        # 使用 [0.01, 1] 范围避免 log(0)
        scores = pd.DataFrame({
            "vix": vix_jump.astype(float).clip(lower=0.01),
            "rv": rv_expansion.astype(float).clip(lower=0.01),
            "gap": gap_down.astype(float).clip(lower=0.01),
            "vol": volume_surge.astype(float).clip(lower=0.01),
        })
        # 加权平均（VIX 和 RV 权重更高，因为它们与 Gamma 相关性更强）
        weights = np.array([0.35, 0.30, 0.20, 0.15])
        proxy_score = (scores * weights).sum(axis=1)
        # 归一化到 [0, 1]
        proxy_score = proxy_score / proxy_score.max() if proxy_score.max() > 0 else proxy_score

        # 二值标签：至少 min_signals 个信号同时触发
        gex_label_proxy = signal_count >= self.min_signals

        # 置信度
        confidence = pd.Series("none", index=idx, dtype=object)
        confidence[signal_count >= 3] = "high"
        confidence[signal_count == 2] = "medium"
        confidence[signal_count == 1] = "low"

        result = ProxyLabelResult(
            gex_label_proxy=gex_label_proxy,
            proxy_score=proxy_score,
            proxy_confidence=confidence,
            vix_jump=vix_jump,
            rv_expansion=rv_expansion,
            gap_down=gap_down,
            volume_surge=volume_surge,
        )

        logger.info(
            f"ProxyLabelGenerator | "
            f"proxy_neg_days={int(result.gex_label_proxy.sum())} | "
            f"high_conf={int((result.proxy_confidence == 'high').sum())} | "
            f"med_conf={int((result.proxy_confidence == 'medium').sum())}"
        )
        return result
