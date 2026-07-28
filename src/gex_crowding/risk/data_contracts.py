"""
风险输入数据契约 — Point-in-Time (PIT) 约束

确保所有风控输入字段的时间可得性，禁止使用未来数据。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import pandas as pd
from loguru import logger


class PITViolationError(Exception):
    """PIT 违规异常"""
    pass


@dataclass
class RiskInputSnapshot:
    """
    风控输入快照 — 统一约束所有风控字段的时间可得性
    
    每个字段必须标注 available_at 时间戳，引擎在执行时校验
    available_at <= decision_time，禁止使用未来数据。
    
    字段定义：
      realized_vol      : 截至 T-1 日的滚动 RV（年化）
      atr               : 截至 T-1 日的 ATR
      regime_state      : 截至 T 日收盘后的 GEX 判定（positive/negative/neutral）
      neg_gex_streak    : 截至 T 日的连续负 GEX 天数
      drawdown_state    : 截至 T-1 日的权益状态（normal/yellow/red）
      heat_state        : 截至 T-1 日的组合热度
      decision_time     : 决策时间点（通常为 T 日收盘后）
    """
    
    realized_vol: float
    atr: float
    regime_state: str  # "positive" / "negative" / "neutral"
    neg_gex_streak: int
    drawdown_state: str  # "normal" / "yellow" / "red"
    heat_state: float
    decision_time: pd.Timestamp
    
    # 可选：每个字段的 available_at 时间戳（用于精细校验）
    realized_vol_available_at: Optional[pd.Timestamp] = None
    atr_available_at: Optional[pd.Timestamp] = None
    regime_state_available_at: Optional[pd.Timestamp] = None
    neg_gex_streak_available_at: Optional[pd.Timestamp] = None
    drawdown_state_available_at: Optional[pd.Timestamp] = None
    heat_state_available_at: Optional[pd.Timestamp] = None
    
    def validate_pit(self, strict: bool = True) -> bool:
        """
        校验 PIT 约束：所有字段的 available_at 必须 <= decision_time
        
        Parameters
        ----------
        strict : 若为 True，校验失败时抛出 PITViolationError；
                 若为 False，仅记录警告并返回 False
        
        Returns
        -------
        bool : 校验是否通过
        """
        violations = []
        
        # 检查每个字段的 available_at
        field_checks = [
            ("realized_vol", self.realized_vol_available_at),
            ("atr", self.atr_available_at),
            ("regime_state", self.regime_state_available_at),
            ("neg_gex_streak", self.neg_gex_streak_available_at),
            ("drawdown_state", self.drawdown_state_available_at),
            ("heat_state", self.heat_state_available_at),
        ]
        
        for field_name, available_at in field_checks:
            if available_at is not None and available_at > self.decision_time:
                violations.append(
                    f"{field_name}: available_at={available_at} > decision_time={self.decision_time}"
                )
        
        if violations:
            msg = f"PIT violation detected: {'; '.join(violations)}"
            if strict:
                raise PITViolationError(msg)
            else:
                logger.warning(msg)
                return False
        
        return True
    
    @classmethod
    def from_series(
        cls,
        idx: int,
        realized_vol: pd.Series,
        atr: pd.Series,
        regime_state: pd.Series,
        neg_gex_streak: pd.Series,
        drawdown_state: pd.Series,
        heat_state: pd.Series,
        decision_time: Optional[pd.Timestamp] = None,
    ) -> "RiskInputSnapshot":
        """
        从时间序列中构建第 idx 行的 RiskInputSnapshot
        
        Parameters
        ----------
        idx : 行索引（整数位置）
        realized_vol, atr, ... : 对应的 pandas Series
        decision_time : 决策时间（默认为 Series 的 index[idx]）
        """
        if decision_time is None:
            decision_time = realized_vol.index[idx]
        
        # 获取当前行的值
        rv = realized_vol.iloc[idx]
        atr_val = atr.iloc[idx]
        regime = regime_state.iloc[idx]
        streak = neg_gex_streak.iloc[idx]
        dd_state = drawdown_state.iloc[idx]
        heat = heat_state.iloc[idx]
        
        # 默认 available_at 为 decision_time（假设数据已正确对齐）
        # 实际使用时应根据数据源的发布延迟设置
        return cls(
            realized_vol=rv,
            atr=atr_val,
            regime_state=regime,
            neg_gex_streak=int(streak),
            drawdown_state=dd_state,
            heat_state=heat,
            decision_time=decision_time,
            realized_vol_available_at=decision_time,
            atr_available_at=decision_time,
            regime_state_available_at=decision_time,
            neg_gex_streak_available_at=decision_time,
            drawdown_state_available_at=decision_time,
            heat_state_available_at=decision_time,
        )
