"""
每日报告生成器 — DailyReportGenerator

报告内容：
  ① 今日信号摘要
  ② GEX 关键价位（Flip / Call Wall / Put Wall）
  ③ crowding score 与分位
  ④ 风控权重与 heat
  ⑤ paper_sim 权益变化与模拟持仓（如有）
  ⑥ PIT 校验状态
  ⑦ 与回测/研究信号的一致性
  ⑧ 是否发生冻结或恢复事件
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from loguru import logger

from gex_crowding.config import RUN_ARTIFACT_DIR
from gex_crowding.monitoring.performance_logger import PerformanceLogger
from gex_crowding.runtime.audit import RuntimeAuditLogger
from gex_crowding.runtime.event_schema import EventType
from gex_crowding.runtime.freeze_switch import FreezeSwitch
from gex_crowding.runtime.state_store import RuntimeStateStore


@dataclass
class DailyReport:
    """每日报告数据"""
    date: str
    signal: dict[str, Any] = field(default_factory=dict)
    gex_key_levels: dict[str, Any] = field(default_factory=dict)
    crowding: dict[str, Any] = field(default_factory=dict)
    risk: dict[str, Any] = field(default_factory=dict)
    paper_sim: dict[str, Any] = field(default_factory=dict)
    pit_status: dict[str, Any] = field(default_factory=dict)
    freeze_status: dict[str, Any] = field(default_factory=dict)
    system_health: dict[str, Any] = field(default_factory=dict)

    def format_text(self) -> str:
        """格式化为文本报告"""
        lines = [
            f"{'='*60}",
            f"  Daily Report — {self.date}",
            f"{'='*60}",
            "",
            "── Signal ──",
            f"  Direction:    {self.signal.get('signal_direction', 'N/A')}",
            f"  Regime:       {self.signal.get('regime_state', 'N/A')}",
            f"  Crowding:     {self.signal.get('crowding_score', 'N/A')}",
            f"  Target Weight:{self.signal.get('target_weight', 'N/A')}",
            f"  Neg Streak:   {self.signal.get('neg_gex_streak', 'N/A')}",
            f"  Gamma Flip:   {self.signal.get('gamma_flip', 'N/A')}",
            "",
            "── GEX Key Levels ──",
            f"  Net GEX:      {self.gex_key_levels.get('net_gex', 'N/A')}",
            f"  Zero Flip:    {self.gex_key_levels.get('zero_gamma_flip', 'N/A')}",
            "",
            "── Risk ──",
            f"  Target Weight:{self.risk.get('target_weight', 'N/A')}",
            f"  Mode:         {self.risk.get('mode', 'N/A')}",
            "",
            "── PIT Status ──",
            f"  Passed:       {self.pit_status.get('passed', 'N/A')}",
        ]

        if self.paper_sim.get("has_data"):
            lines.extend([
                "",
                "── Paper Sim ──",
                f"  Equity:       ${self.paper_sim.get('equity', 0):,.0f}",
                f"  Daily Return: {self.paper_sim.get('daily_return', 0):.2%}",
                f"  Positions:    {self.paper_sim.get('position_count', 0)}",
            ])

        if self.freeze_status.get("is_frozen"):
            lines.extend([
                "",
                f"🚨 FROZEN: {self.freeze_status.get('reason', 'unknown')}",
                f"   Since: {self.freeze_status.get('frozen_at', 'N/A')}",
            ])

        lines.extend(["", f"{'='*60}"])
        return "\n".join(lines)


class DailyReportGenerator:
    """每日报告生成器"""

    def __init__(
        self,
        state_store: Optional[RuntimeStateStore] = None,
        freeze_switch: Optional[FreezeSwitch] = None,
        audit_logger: Optional[RuntimeAuditLogger] = None,
        report_dir: Optional[Path] = None,
    ):
        self._store = state_store or RuntimeStateStore()
        self._freeze = freeze_switch or FreezeSwitch()
        self._audit = audit_logger or RuntimeAuditLogger()
        self._report_dir = report_dir or (RUN_ARTIFACT_DIR / "reports")
        self._report_dir.mkdir(parents=True, exist_ok=True)
        self._perf = PerformanceLogger(state_store=self._store)

    def generate(self, trade_date: Optional[pd.Timestamp] = None) -> DailyReport:
        """生成每日报告"""
        if trade_date is None:
            trade_date = pd.Timestamp.now(tz="UTC")

        state = self._store.load()

        # 信号数据
        signal = state.latest_signal

        # GEX 关键价位
        gex_levels = signal.get("details", {})

        # 风控
        risk_info = {
            "target_weight": signal.get("target_weight", 0),
            "mode": signal.get("mode", "signal_only"),
        }

        # PIT 状态
        pit_status = {
            "passed": signal.get("pit_passed", True),
        }

        # Paper Sim
        paper_info = {"has_data": len(state.paper_positions) > 0}
        if paper_info["has_data"]:
            perf_snap = self._perf.get_latest_snapshot()
            paper_info.update({
                "equity": state.equity,
                "daily_return": perf_snap.daily_return if perf_snap else 0,
                "position_count": len(state.paper_positions),
            })

        # 冻结状态
        freeze_info = {
            "is_frozen": self._freeze.is_frozen,
            "reason": self._freeze.state.freeze_reason.value if self._freeze.state.freeze_reason else None,
            "frozen_at": self._freeze.state.frozen_at.isoformat() if self._freeze.state.frozen_at else None,
        }

        report = DailyReport(
            date=trade_date.strftime("%Y-%m-%d"),
            signal=signal,
            gex_key_levels=gex_levels,
            crowding={"score": signal.get("crowding_score", 0)},
            risk=risk_info,
            paper_sim=paper_info,
            pit_status=pit_status,
            freeze_status=freeze_info,
        )

        # 保存报告
        report_text = report.format_text()
        report_file = self._report_dir / f"{trade_date.strftime('%Y-%m-%d')}.txt"
        report_file.write_text(report_text, encoding="utf-8")
        logger.info(f"Daily report generated: {report_file}")

        # 审计日志
        self._audit.log(EventType.REPORT_GENERATED, payload={"report_file": str(report_file)})

        return report
