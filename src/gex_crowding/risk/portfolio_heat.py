"""
组合热度管理模块 — 相关性调整的组合风险估计

热度定义（升级自简单加总）：
  heat ≈ sqrt(w^T × Σ × w)
  
其中 Σ 为 HEAT_CORR_LOOKBACK（60 日）rolling covariance 矩阵，
w 为持仓权重向量。

对高相关资产（如 SPY/QQQ）自动放大风险估计，
对低相关资产不过度高估。

单资产简化退化：
  当只有单一标的时，退化为 heat = |w| × σ

热度上限：
  PORTFOLIO_HEAT_MAX = 0.06（6%）
  新开仓前检查 current_heat + marginal_heat <= heat_max
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import HEAT_CORR_LOOKBACK, PORTFOLIO_HEAT_MAX


@dataclass
class HeatCheckResult:
    """热度检查结果"""
    current_heat: float
    marginal_heat: float  # 新开仓的边际热度
    total_heat: float  # current + marginal
    heat_cap: float  # 热度上限
    allowed: bool  # 是否允许开仓
    capped_weight: Optional[float] = None  # 如果需要裁剪，建议的仓位上限


class PortfolioHeatManager:
    """
    组合热度管理器 — 相关性调整的组合风险估计
    
    热度公式：
      heat ≈ sqrt(w^T × Σ × w)
    
    与 VolTargetSizer 的关系：
      VolTargetSizer 决定"理论仓位"，
      PortfolioHeatManager 决定"实际上限"，
      取 min(theoretical, heat_limited)
    """
    
    def __init__(
        self,
        heat_max: float = PORTFOLIO_HEAT_MAX,
        corr_lookback: int = HEAT_CORR_LOOKBACK,
    ):
        self.heat_max = heat_max
        self.corr_lookback = corr_lookback
        
        # 历史收益率数据（用于计算协方差矩阵）
        self._returns_history: Optional[pd.DataFrame] = None
        self._current_positions: dict[str, float] = {}  # symbol -> weight
    
    def update_returns(self, returns: pd.Series, date: pd.Timestamp):
        """
        更新历史收益率数据
        
        Parameters
        ----------
        returns : 当日各标的收益率（index=symbol, value=return）
        date : 当前日期
        """
        if self._returns_history is None:
            self._returns_history = pd.DataFrame(index=[date], columns=returns.index, dtype=float)
            self._returns_history.loc[date] = returns.values
        else:
            self._returns_history.loc[date] = returns.values
            # 只保留最近 corr_lookback 天
            if len(self._returns_history) > self.corr_lookback:
                self._returns_history = self._returns_history.iloc[-self.corr_lookback:]
    
    def compute_heat(
        self,
        weights: dict[str, float],
        returns: Optional[pd.DataFrame] = None,
    ) -> float:
        """
        计算组合热度（相关性调整）
        
        Parameters
        ----------
        weights : 持仓权重 {symbol: weight}
        returns : 历史收益率 DataFrame（可选，默认使用内部历史）
        
        Returns
        -------
        float : 热度值（如 0.05 = 5%）
        """
        if not weights:
            return 0.0
        
        returns = returns if returns is not None else self._returns_history
        
        if returns is None or len(returns) < 2:
            # 无历史数据，退化为简单加总
            return self._simple_heat(weights)
        
        # 提取有持仓的标的
        symbols = list(weights.keys())
        w = np.array([weights[s] for s in symbols])
        
        # 计算协方差矩阵
        cov_matrix = returns[symbols].cov().values
        
        # heat = sqrt(w^T × Σ × w)
        heat = np.sqrt(w.T @ cov_matrix @ w)
        
        # 年化处理（假设日收益率）
        heat_annual = heat * np.sqrt(252)
        
        return float(heat_annual)
    
    def _simple_heat(self, weights: dict[str, float]) -> float:
        """
        简单热度计算（无历史数据时的退化版本）
        
        退化为：heat = Σ |w_i| × σ_i
        其中 σ_i 使用默认估计（如 15% 年化波动率）
        """
        # 默认年化波动率估计
        default_vol = 0.15
        
        heat = sum(abs(w) * default_vol for w in weights.values())
        return heat
    
    def check_and_cap(
        self,
        current_weights: dict[str, float],
        new_symbol: str,
        new_weight: float,
        returns: Optional[pd.DataFrame] = None,
    ) -> HeatCheckResult:
        """
        检查新开仓后的热度是否超限
        
        Parameters
        ----------
        current_weights : 当前持仓权重
        new_symbol : 新开仓标的
        new_weight : 新仓位权重
        returns : 历史收益率（可选）
        
        Returns
        -------
        HeatCheckResult
        """
        # 当前热度
        current_heat = self.compute_heat(current_weights, returns)
        
        # 加入新仓位后的热度
        test_weights = current_weights.copy()
        test_weights[new_symbol] = new_weight
        total_heat = self.compute_heat(test_weights, returns)
        
        # 边际热度
        marginal_heat = total_heat - current_heat
        
        # 检查是否超限
        allowed = total_heat <= self.heat_max
        
        capped_weight = None
        if not allowed:
            # 计算允许的最大仓位（二分查找）
            capped_weight = self._find_max_weight(
                current_weights, new_symbol, returns
            )
            logger.info(
                f"[PortfolioHeatManager] Heat cap triggered: "
                f"total={total_heat:.3%} > max={self.heat_max:.3%}, "
                f"weight capped at {capped_weight:.3f}"
            )
        
        return HeatCheckResult(
            current_heat=current_heat,
            marginal_heat=marginal_heat,
            total_heat=total_heat,
            heat_cap=self.heat_max,
            allowed=allowed,
            capped_weight=capped_weight,
        )
    
    def _find_max_weight(
        self,
        current_weights: dict[str, float],
        symbol: str,
        returns: Optional[pd.DataFrame],
    ) -> float:
        """
        二分查找允许的最大仓位权重
        
        使得 compute_heat(current_weights + {symbol: max_weight}) <= heat_max
        """
        low, high = 0.0, 1.0
        
        for _ in range(20):  # 二分查找 20 次
            mid = (low + high) / 2
            test_weights = current_weights.copy()
            test_weights[symbol] = mid
            heat = self.compute_heat(test_weights, returns)
            
            if heat <= self.heat_max:
                low = mid
            else:
                high = mid
            
            if high - low < 0.01:
                break
        
        return low
    
    def reset(self):
        """重置状态"""
        self._returns_history = None
        self._current_positions = {}
