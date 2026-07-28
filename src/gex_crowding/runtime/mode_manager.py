"""
运行模式管理器 — RuntimeModeManager

仅支持两种模式：
  signal_only : 只生成信号 + 风控权重 + 日报，不产生模拟成交
  paper_sim   : 按 target_weight 与调仓规则生成本地模拟持仓/成交/权益曲线

切换原则：
  - 默认从 signal_only 开始
  - 模式切换需要 CLI 明确指定，不允许隐式自动升级
  - 切换到 paper_sim 前需有连续稳定的 signal_only 运行记录
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

import pandas as pd
from loguru import logger

from gex_crowding.config import TRADING_MODE


class RuntimeMode(str, Enum):
    """运行时模式"""
    SIGNAL_ONLY = "signal_only"
    PAPER_SIM = "paper_sim"


@dataclass
class ModeState:
    """模式状态"""
    current_mode: RuntimeMode
    switched_at: Optional[pd.Timestamp] = None
    previous_mode: Optional[RuntimeMode] = None
    signal_only_stable_runs: int = 0  # signal_only 连续成功运行次数

    def to_dict(self) -> dict:
        return {
            "current_mode": self.current_mode.value,
            "switched_at": self.switched_at.isoformat() if self.switched_at else None,
            "previous_mode": self.previous_mode.value if self.previous_mode else None,
            "signal_only_stable_runs": self.signal_only_stable_runs,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ModeState":
        return cls(
            current_mode=RuntimeMode(d.get("current_mode", "signal_only")),
            switched_at=pd.Timestamp(d["switched_at"]) if d.get("switched_at") else None,
            previous_mode=RuntimeMode(d["previous_mode"]) if d.get("previous_mode") else None,
            signal_only_stable_runs=d.get("signal_only_stable_runs", 0),
        )


class RuntimeModeManager:
    """
    运行模式管理器

    管理模式切换、稳定性追踪和安全约束。
    """

    # 切换到 paper_sim 前要求的最少稳定运行次数
    MIN_STABLE_RUNS_FOR_PAPER: int = 10

    def __init__(self, state: Optional[ModeState] = None):
        if state is not None:
            self._state = state
        else:
            mode = RuntimeMode(TRADING_MODE)
            self._state = ModeState(
                current_mode=mode,
                switched_at=pd.Timestamp.now(tz="UTC"),
            )
        logger.info(f"RuntimeModeManager initialized: mode={self._state.current_mode.value}")

    @property
    def mode(self) -> RuntimeMode:
        """当前运行模式"""
        return self._state.current_mode

    @property
    def state(self) -> ModeState:
        return self._state

    @property
    def is_signal_only(self) -> bool:
        return self._state.current_mode == RuntimeMode.SIGNAL_ONLY

    @property
    def is_paper_sim(self) -> bool:
        return self._state.current_mode == RuntimeMode.PAPER_SIM

    def record_successful_run(self) -> None:
        """记录一次成功的 signal_only 运行"""
        if self._state.current_mode == RuntimeMode.SIGNAL_ONLY:
            self._state.signal_only_stable_runs += 1

    def switch_mode(self, target_mode: RuntimeMode, confirmation: str = "") -> ModeState:
        """
        切换运行模式

        Parameters
        ----------
        target_mode : 目标模式
        confirmation : 确认码（切换到 paper_sim 需要非空确认）

        Returns
        -------
        ModeState : 更新后的状态

        Raises
        ------
        ValueError : 模式切换不满足前置条件时
        """
        if target_mode == self._state.current_mode:
            logger.info(f"Already in {target_mode.value} mode, no-op")
            return self._state

        # 切换到 paper_sim 的安全检查
        if target_mode == RuntimeMode.PAPER_SIM:
            if not confirmation:
                raise ValueError(
                    "Switching to paper_sim requires explicit confirmation. "
                    "Pass a non-empty confirmation string."
                )
            if self._state.signal_only_stable_runs < self.MIN_STABLE_RUNS_FOR_PAPER:
                raise ValueError(
                    f"Need {self.MIN_STABLE_RUNS_FOR_PAPER} stable signal_only runs "
                    f"before switching to paper_sim. "
                    f"Current: {self._state.signal_only_stable_runs}"
                )

        self._state = ModeState(
            current_mode=target_mode,
            switched_at=pd.Timestamp.now(tz="UTC"),
            previous_mode=self._state.current_mode,
            signal_only_stable_runs=self._state.signal_only_stable_runs,
        )
        logger.info(
            f"Mode switched: {self._state.previous_mode.value} → {target_mode.value}"
        )
        return self._state

    def should_run_paper_sim(self) -> bool:
        """当前是否应执行 paper_sim 调仓"""
        return self._state.current_mode == RuntimeMode.PAPER_SIM
