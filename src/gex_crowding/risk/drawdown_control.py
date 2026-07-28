"""
回撤控制模块 — 三级响应 + 熔断冷却

三级响应机制：
  ① 黄色预警（回撤 > MAX_DRAWDOWN_CIRCUIT_BREAKER × 0.6，即 9%）
     → 仓位减半 + 日志告警
  ② 红色熔断（回撤 > 15%）
     → 全部平仓，暂停交易 5 日
  ③ 恢复期（熔断后 5 日内）
     → 仓位上限 = 正常仓位 × 0.5，渐进恢复
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import pandas as pd
from loguru import logger

from gex_crowding.config import (
    CIRCUIT_BREAKER_COOLDOWN_DAYS,
    CIRCUIT_BREAKER_YELLOW_PCT,
    MAX_DRAWDOWN_CIRCUIT_BREAKER,
)


@dataclass
class DrawdownState:
    """回撤状态"""
    state: str  # "normal" / "yellow" / "red" / "recovery"
    current_drawdown: float
    peak_equity: float
    circuit_breaker_triggered: bool = False
    circuit_breaker_date: Optional[pd.Timestamp] = None
    cooldown_remaining_days: int = 0
    position_cap: float = 1.0  # 仓位上限系数（1.0 = 正常，0.5 = 减半）


@dataclass
class CircuitBreakerEvent:
    """熔断事件记录"""
    trigger_date: pd.Timestamp
    trigger_drawdown: float
    cooldown_days: int
    recovery_date: Optional[pd.Timestamp] = None


class DrawdownController:
    """
    回撤控制器 — 账户级风控（最高优先级）
    
    实时回撤监控：
      current_drawdown = (peak - current) / peak
    
    三级响应：
      ① 黄色预警（DD > 9%）→ 仓位减半
      ② 红色熔断（DD > 15%）→ 全部平仓 + 冻结 5 日
      ③ 恢复期（冷却中）→ 仓位上限 × 0.5
    
    冷却期结束后自动恢复，记录熔断事件供事后分析。
    """
    
    def __init__(
        self,
        max_drawdown: float = MAX_DRAWDOWN_CIRCUIT_BREAKER,
        yellow_pct: float = CIRCUIT_BREAKER_YELLOW_PCT,
        cooldown_days: int = CIRCUIT_BREAKER_COOLDOWN_DAYS,
    ):
        self.max_drawdown = max_drawdown
        self.yellow_threshold = max_drawdown * yellow_pct
        self.cooldown_days = cooldown_days
        
        # 状态追踪
        self._peak_equity = 0.0
        self._state = DrawdownState(
            state="normal",
            current_drawdown=0.0,
            peak_equity=0.0,
        )
        self._circuit_breaker_events: list[CircuitBreakerEvent] = []
        self._current_event: Optional[CircuitBreakerEvent] = None
    
    @property
    def state(self) -> DrawdownState:
        return self._state
    
    @property
    def circuit_breaker_events(self) -> list[CircuitBreakerEvent]:
        return self._circuit_breaker_events
    
    def check(
        self,
        current_equity: float,
        current_date: pd.Timestamp,
    ) -> DrawdownState:
        """
        检查回撤状态并更新
        
        Parameters
        ----------
        current_equity : 当前权益
        current_date : 当前日期
        
        Returns
        -------
        DrawdownState
        """
        # 更新峰值
        if current_equity > self._peak_equity:
            self._peak_equity = current_equity
        
        # 计算当前回撤
        if self._peak_equity > 0:
            current_dd = (self._peak_equity - current_equity) / self._peak_equity
        else:
            current_dd = 0.0
        
        # 处理冷却期倒计时（红色熔断或恢复期）
        if self._state.state in ("red", "recovery") and self._current_event:
            days_since_trigger = (
                current_date - self._current_event.trigger_date
            ).days
            remaining = self.cooldown_days - days_since_trigger
            
            if remaining <= 0:
                # 冷却期结束，完全恢复
                self._state = DrawdownState(
                    state="normal",
                    current_drawdown=current_dd,
                    peak_equity=self._peak_equity,
                    circuit_breaker_triggered=False,
                    cooldown_remaining_days=0,
                    position_cap=1.0,
                )
                self._current_event.recovery_date = current_date
                logger.info(
                    f"[DrawdownController] Recovery complete at {current_date}, "
                    f"DD={current_dd:.2%}"
                )
            else:
                # 仍在恢复期
                self._state.cooldown_remaining_days = remaining
                self._state.current_drawdown = current_dd
                return self._state
        
        # 检查是否触发红色熔断
        if current_dd >= self.max_drawdown:
            if self._state.state != "red":
                # 新触发熔断
                event = CircuitBreakerEvent(
                    trigger_date=current_date,
                    trigger_drawdown=current_dd,
                    cooldown_days=self.cooldown_days,
                )
                self._circuit_breaker_events.append(event)
                self._current_event = event
                
                logger.warning(
                    f"[DrawdownController] CIRCUIT BREAKER TRIGGERED at {current_date}, "
                    f"DD={current_dd:.2%} >= {self.max_drawdown:.2%}, "
                    f"cooldown={self.cooldown_days} days"
                )
            
            self._state = DrawdownState(
                state="red",
                current_drawdown=current_dd,
                peak_equity=self._peak_equity,
                circuit_breaker_triggered=True,
                circuit_breaker_date=current_date,
                cooldown_remaining_days=self.cooldown_days,
                position_cap=0.0,  # 全部平仓
            )
            return self._state
        
        # 检查是否触发黄色预警
        if current_dd >= self.yellow_threshold:
            if self._state.state not in ("yellow", "red", "recovery"):
                logger.info(
                    f"[DrawdownController] YELLOW WARNING at {current_date}, "
                    f"DD={current_dd:.2%} >= {self.yellow_threshold:.2%}, "
                    f"position capped at 50%"
                )
            
            self._state = DrawdownState(
                state="yellow",
                current_drawdown=current_dd,
                peak_equity=self._peak_equity,
                circuit_breaker_triggered=False,
                cooldown_remaining_days=0,
                position_cap=0.5,  # 仓位减半
            )
            return self._state
        
        # 正常状态
        self._state = DrawdownState(
            state="normal",
            current_drawdown=current_dd,
            peak_equity=self._peak_equity,
            circuit_breaker_triggered=False,
            cooldown_remaining_days=0,
            position_cap=1.0,
        )
        return self._state
    
    def is_account_frozen(self) -> bool:
        """检查账户是否冻结（红色熔断或恢复期）"""
        return self._state.state in ("red", "recovery")
    
    def get_position_cap(self) -> float:
        """获取当前仓位上限系数"""
        return self._state.position_cap
    
    def reset(self):
        """重置状态（用于新回测）"""
        self._peak_equity = 0.0
        self._state = DrawdownState(
            state="normal",
            current_drawdown=0.0,
            peak_equity=0.0,
        )
        self._circuit_breaker_events = []
        self._current_event = None
