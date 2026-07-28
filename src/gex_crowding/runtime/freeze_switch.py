"""
运行冻结开关 — FreezeSwitch

阶段四核心安全机制："先学会停"。

冻结触发条件：
  ① PIT 连续失败（连续 N 次校验不通过）
  ② 数据陈旧超阈值（超过 MAX_STALE_DATA_HOURS）
  ③ 日内模拟亏损超过 MAX_DAILY_LOSS_PCT
  ④ CLI 手动冻结

冻结后行为：
  - 禁止继续推进新的 paper 调仓
  - 仅允许发告警和生成诊断报告
  - 需要显式 CLI 解冻才能恢复
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional

import pandas as pd
from loguru import logger


class FreezeReason(str, Enum):
    """冻结原因"""
    MANUAL = "manual"                    # CLI 手动冻结
    PIT_FAILURE = "pit_failure"          # PIT 连续失败
    STALE_DATA = "stale_data"            # 数据陈旧
    DAILY_LOSS = "daily_loss"            # 日内模拟亏损超限
    PIPELINE_ERROR = "pipeline_error"    # 管道执行错误
    STATE_CORRUPTION = "state_corruption"  # 状态损坏


@dataclass
class FreezeState:
    """冻结状态记录"""
    is_frozen: bool = False
    freeze_reason: Optional[FreezeReason] = None
    frozen_at: Optional[pd.Timestamp] = None
    freeze_message: str = ""
    consecutive_failures: int = 0  # 触发冻结的连续失败次数

    def to_dict(self) -> dict:
        return {
            "is_frozen": self.is_frozen,
            "freeze_reason": self.freeze_reason.value if self.freeze_reason else None,
            "frozen_at": self.frozen_at.isoformat() if self.frozen_at else None,
            "freeze_message": self.freeze_message,
            "consecutive_failures": self.consecutive_failures,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "FreezeState":
        return cls(
            is_frozen=d.get("is_frozen", False),
            freeze_reason=FreezeReason(d["freeze_reason"]) if d.get("freeze_reason") else None,
            frozen_at=pd.Timestamp(d["frozen_at"]) if d.get("frozen_at") else None,
            freeze_message=d.get("freeze_message", ""),
            consecutive_failures=d.get("consecutive_failures", 0),
        )


class FreezeSwitch:
    """
    运行冻结开关管理器

    维护全局冻结状态，提供冻结/解冻/检查接口。
    冻结状态持久化由 RuntimeStateStore 负责。
    """

    def __init__(self, state: Optional[FreezeState] = None):
        self._state = state or FreezeState()
        self._freeze_callbacks: list = []
        self._unfreeze_callbacks: list = []

    @property
    def is_frozen(self) -> bool:
        """当前是否处于冻结状态"""
        return self._state.is_frozen

    @property
    def state(self) -> FreezeState:
        """当前冻结状态"""
        return self._state

    def freeze(
        self,
        reason: FreezeReason,
        message: str = "",
        consecutive_failures: int = 1,
    ) -> FreezeState:
        """
        触发冻结

        Parameters
        ----------
        reason : 冻结原因
        message : 详细描述
        consecutive_failures : 触发冻结的连续失败次数

        Returns
        -------
        FreezeState : 更新后的状态
        """
        if self._state.is_frozen:
            logger.warning(
                f"Already frozen (reason={self._state.freeze_reason}), "
                f"ignoring duplicate freeze request"
            )
            return self._state

        self._state = FreezeState(
            is_frozen=True,
            freeze_reason=reason,
            frozen_at=pd.Timestamp.now(tz="UTC"),
            freeze_message=message,
            consecutive_failures=consecutive_failures,
        )
        logger.critical(
            f"FREEZE TRIGGERED: reason={reason.value}, "
            f"failures={consecutive_failures}, msg={message}"
        )

        for cb in self._freeze_callbacks:
            try:
                cb(self._state)
            except Exception as e:
                logger.error(f"Freeze callback error: {e}")

        return self._state

    def unfreeze(self, confirmation: str = "") -> FreezeState:
        """
        解冻（需要人工确认）

        Parameters
        ----------
        confirmation : 确认码（非空字符串即可）

        Returns
        -------
        FreezeState : 更新后的状态
        """
        if not self._state.is_frozen:
            logger.info("Not frozen, unfreeze is no-op")
            return self._state

        if not confirmation:
            logger.warning("Unfreeze requires confirmation code, rejected")
            return self._state

        old_state = self._state
        self._state = FreezeState()  # reset
        logger.info(
            f"UNFREEZE: was frozen for {old_state.freeze_reason}, "
            f"duration={pd.Timestamp.now(tz='UTC') - old_state.frozen_at}"
        )

        for cb in self._unfreeze_callbacks:
            try:
                cb(old_state)
            except Exception as e:
                logger.error(f"Unfreeze callback error: {e}")

        return self._state

    def check_freeze_pit_failure(
        self,
        pit_passed: bool,
        threshold: int = 1,
    ) -> bool:
        """
        检查 PIT 失败是否应触发冻结

        Parameters
        ----------
        pit_passed : 本次 PIT 校验是否通过
        threshold : 连续失败多少次触发冻结（默认 1 次即触发）

        Returns
        -------
        bool : 是否触发了冻结
        """
        if not pit_passed:
            self._state.consecutive_failures += 1
            if self._state.consecutive_failures >= threshold:
                self.freeze(
                    reason=FreezeReason.PIT_FAILURE,
                    message=f"PIT validation failed {self._state.consecutive_failures} consecutive times",
                    consecutive_failures=self._state.consecutive_failures,
                )
                return True
        else:
            # PIT 通过，重置计数
            self._state.consecutive_failures = 0

        return False

    def check_freeze_daily_loss(
        self,
        daily_pnl: float,
        equity: float,
        max_loss_pct: float = 0.03,
    ) -> bool:
        """
        检查日内模拟亏损是否应触发冻结

        Returns
        -------
        bool : 是否触发了冻结
        """
        if equity <= 0:
            return False
        loss_pct = abs(min(daily_pnl, 0)) / equity
        if loss_pct >= max_loss_pct:
            self.freeze(
                reason=FreezeReason.DAILY_LOSS,
                message=f"Daily loss {loss_pct:.2%} >= {max_loss_pct:.2%} threshold",
            )
            return True
        return False

    def on_freeze(self, callback) -> None:
        """注册冻结回调"""
        self._freeze_callbacks.append(callback)

    def on_unfreeze(self, callback) -> None:
        """注册解冻回调"""
        self._unfreeze_callbacks.append(callback)
