"""
系统运行报告 — RuntimeReportGenerator

专门展示系统运行指标（与策略日报分离）：
  - 任务成功率
  - 平均耗时
  - 告警次数
  - stale-data 次数
  - parity mismatch 次数
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd
from loguru import logger

from gex_crowding.runtime.audit import RuntimeAuditLogger
from gex_crowding.runtime.event_schema import EventType


@dataclass
class RuntimeReport:
    """系统运行报告"""
    period_hours: int = 24
    pipeline_runs: int = 0
    pipeline_failures: int = 0
    success_rate_pct: float = 0.0
    pit_failures: int = 0
    stale_data_events: int = 0
    parity_checks: int = 0
    parity_mismatches: int = 0
    freeze_events: int = 0
    alert_count: int = 0
    health_checks: int = 0
    health_failures: int = 0

    def format_text(self) -> str:
        lines = [
            f"{'='*60}",
            f"  Runtime Report (last {self.period_hours}h)",
            f"{'='*60}",
            "",
            "── Pipeline ──",
            f"  Runs:         {self.pipeline_runs}",
            f"  Failures:     {self.pipeline_failures}",
            f"  Success Rate: {self.success_rate_pct:.1f}%",
            "",
            "── Data Quality ──",
            f"  PIT Failures:  {self.pit_failures}",
            f"  Stale Data:    {self.stale_data_events}",
            f"  Parity Checks: {self.parity_checks}",
            f"  Mismatches:    {self.parity_mismatches}",
            "",
            "── System ──",
            f"  Freeze Events: {self.freeze_events}",
            f"  Alerts Sent:   {self.alert_count}",
            f"  Health Checks: {self.health_checks}",
            f"  Health Fails:  {self.health_failures}",
            "",
            f"{'='*60}",
        ]
        return "\n".join(lines)


class RuntimeReportGenerator:
    """系统运行报告生成器"""

    def __init__(self, audit_logger: Optional[RuntimeAuditLogger] = None):
        self._audit = audit_logger or RuntimeAuditLogger()

    def generate(self, period_hours: int = 24) -> RuntimeReport:
        """生成系统运行报告"""
        since = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=period_hours)

        pipeline_runs = self._audit.count_events(EventType.PIPELINE_STARTED, since=since)
        pipeline_failures = self._audit.count_events(EventType.PIPELINE_FAILED, since=since)
        pit_events = self._audit.count_events(EventType.PIT_VALIDATED, since=since)
        stale_events = self._audit.count_events(EventType.STALE_DATA_DETECTED, since=since)
        parity_events = self._audit.count_events(EventType.PARITY_CHECKED, since=since)
        freeze_events = self._audit.count_events(EventType.FREEZE_TRIGGERED, since=since)
        alert_events = self._audit.count_events(EventType.ALERT_SENT, since=since)
        health_events = self._audit.count_events(EventType.HEALTH_CHECKED, since=since)

        success_rate = (
            (pipeline_runs - pipeline_failures) / pipeline_runs * 100
            if pipeline_runs > 0 else 0.0
        )

        report = RuntimeReport(
            period_hours=period_hours,
            pipeline_runs=pipeline_runs,
            pipeline_failures=pipeline_failures,
            success_rate_pct=round(success_rate, 1),
            pit_failures=pit_events,
            stale_data_events=stale_events,
            parity_checks=parity_events,
            parity_mismatches=0,  # TODO: extract from parity event payloads
            freeze_events=freeze_events,
            alert_count=alert_events,
            health_checks=health_events,
            health_failures=0,  # TODO: extract from health event payloads
        )

        logger.info(f"Runtime report generated (period={period_hours}h, runs={pipeline_runs})")
        return report
