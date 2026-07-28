"""
系统监控面板 — SystemMonitor

监控指标：
  ① runtime 最新状态
  ② 最近一次信号结果
  ③ 最近一次 paper-sim 调仓
  ④ 数据新鲜度
  ⑤ 任务耗时
  ⑥ 风控冻结状态
  ⑦ parity check 通过率
  ⑧ stale-data 次数
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd
from loguru import logger

from gex_crowding.runtime.audit import RuntimeAuditLogger
from gex_crowding.runtime.event_schema import EventType
from gex_crowding.runtime.freeze_switch import FreezeSwitch
from gex_crowding.runtime.mode_manager import RuntimeModeManager
from gex_crowding.runtime.state_store import RuntimeStateStore


@dataclass
class MonitorSnapshot:
    """监控快照"""
    mode: str = ""
    is_frozen: bool = False
    freeze_reason: str = ""
    equity: float = 0.0
    run_count: int = 0
    last_run_at: str = ""
    last_signal: dict[str, Any] = field(default_factory=dict)
    position_count: int = 0
    stale_data_count: int = 0
    pit_failure_count: int = 0

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "is_frozen": self.is_frozen,
            "freeze_reason": self.freeze_reason,
            "equity": self.equity,
            "run_count": self.run_count,
            "last_run_at": self.last_run_at,
            "last_signal": self.last_signal,
            "position_count": self.position_count,
            "stale_data_count": self.stale_data_count,
            "pit_failure_count": self.pit_failure_count,
        }


class SystemMonitor:
    """
    系统监控面板

    汇总运行时状态、信号结果、冻结状态和运行指标。
    """

    def __init__(
        self,
        state_store: Optional[RuntimeStateStore] = None,
        mode_manager: Optional[RuntimeModeManager] = None,
        freeze_switch: Optional[FreezeSwitch] = None,
        audit_logger: Optional[RuntimeAuditLogger] = None,
    ):
        self._store = state_store or RuntimeStateStore()
        self._mode = mode_manager or RuntimeModeManager()
        self._freeze = freeze_switch or FreezeSwitch()
        self._audit = audit_logger or RuntimeAuditLogger()

    def get_snapshot(self) -> MonitorSnapshot:
        """获取当前监控快照"""
        state = self._store.load()
        freeze_state = self._freeze.state

        # 统计 PIT 失败次数
        pit_failures = self._audit.count_events(
            event_type=EventType.PIT_VALIDATED,
            since=pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=24),
        )

        # 统计 stale data 事件
        stale_events = self._audit.count_events(
            event_type=EventType.STALE_DATA_DETECTED,
            since=pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=24),
        )

        return MonitorSnapshot(
            mode=self._mode.mode.value,
            is_frozen=freeze_state.is_frozen,
            freeze_reason=freeze_state.freeze_reason.value if freeze_state.freeze_reason else "",
            equity=state.equity,
            run_count=state.run_count,
            last_run_at=state.last_successful_run_at or "",
            last_signal=state.latest_signal,
            position_count=len(state.paper_positions),
            stale_data_count=stale_events,
            pit_failure_count=pit_failures,
        )

    def format_status(self) -> str:
        """格式化为可读状态文本"""
        snap = self.get_snapshot()
        lines = [
            f"=== System Monitor ===",
            f"Mode:          {snap.mode}",
            f"Frozen:        {snap.is_frozen} ({snap.freeze_reason})",
            f"Equity:        ${snap.equity:,.0f}",
            f"Run Count:     {snap.run_count}",
            f"Last Run:      {snap.last_run_at}",
            f"Positions:     {snap.position_count}",
            f"PIT Failures:  {snap.pit_failure_count} (24h)",
            f"Stale Data:    {snap.stale_data_count} (24h)",
        ]
        if snap.last_signal:
            lines.append(f"Last Signal:   {snap.last_signal.get('signal_direction', 'N/A')}")
            lines.append(f"  Regime:      {snap.last_signal.get('regime_state', 'N/A')}")
            lines.append(f"  Crowding:    {snap.last_signal.get('crowding_score', 'N/A')}")
            lines.append(f"  Weight:      {snap.last_signal.get('target_weight', 'N/A')}")
        return "\n".join(lines)
