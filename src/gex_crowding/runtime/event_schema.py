"""
审计事件统一数据结构

定义所有运行时事件的标准化 Schema，确保 append-only 审计日志的一致性。

事件类型（最小集）：
  pipeline_started   — 信号管道启动
  data_loaded        — 原始数据加载完成
  pit_validated      — PIT 校验通过/失败
  signal_generated   — 信号生成完成
  risk_capped        — 风控裁剪仓位
  paper_rebalanced   — PaperSim 调仓
  report_generated   — 报告生成
  alert_sent         — 告警推送
  pipeline_failed    — 管道执行失败
  runtime_recovered  — 运行时恢复
  freeze_triggered   — 冻结触发
  unfreeze_triggered — 解冻触发
  parity_checked     — 一致性检查
  health_checked     — 健康检查
  stale_data_detected— 数据陈旧检测
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Optional

import pandas as pd


class EventType(str, Enum):
    """审计事件类型枚举"""
    PIPELINE_STARTED = "pipeline_started"
    DATA_LOADED = "data_loaded"
    PIT_VALIDATED = "pit_validated"
    SIGNAL_GENERATED = "signal_generated"
    RISK_CAPPED = "risk_capped"
    PAPER_REBALANCED = "paper_rebalanced"
    REPORT_GENERATED = "report_generated"
    ALERT_SENT = "alert_sent"
    PIPELINE_FAILED = "pipeline_failed"
    RUNTIME_RECOVERED = "runtime_recovered"
    FREEZE_TRIGGERED = "freeze_triggered"
    UNFREEZE_TRIGGERED = "unfreeze_triggered"
    PARITY_CHECKED = "parity_checked"
    HEALTH_CHECKED = "health_checked"
    STALE_DATA_DETECTED = "stale_data_detected"
    RECONCILIATION = "reconciliation"


class Severity(str, Enum):
    """事件严重程度"""
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass(frozen=True)
class AuditEvent:
    """
    不可变审计事件记录

    每个事件拥有全局唯一 event_id、所属 run_id（单次管道运行）、
    事件类型、时间戳、标的范围、负载 JSON、严重程度和血缘引用。

    原则：append-only，不覆写历史事件。
    """
    event_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    run_id: str = ""
    event_type: EventType = EventType.PIPELINE_STARTED
    event_ts: pd.Timestamp = field(default_factory=lambda: pd.Timestamp.now(tz="UTC"))
    symbol_scope: str = ""
    payload_json: dict[str, Any] = field(default_factory=dict)
    severity: Severity = Severity.INFO
    lineage_ref: str = ""  # 引用上游事件的 event_id

    def to_dict(self) -> dict[str, Any]:
        """序列化为字典（用于 JSON / SQLite 存储）"""
        return {
            "event_id": self.event_id,
            "run_id": self.run_id,
            "event_type": self.event_type.value,
            "event_ts": self.event_ts.isoformat(),
            "symbol_scope": self.symbol_scope,
            "payload_json": self.payload_json,
            "severity": self.severity.value,
            "lineage_ref": self.lineage_ref,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AuditEvent":
        """从字典反序列化"""
        return cls(
            event_id=d.get("event_id", str(uuid.uuid4())),
            run_id=d.get("run_id", ""),
            event_type=EventType(d["event_type"]),
            event_ts=pd.Timestamp(d["event_ts"]),
            symbol_scope=d.get("symbol_scope", ""),
            payload_json=d.get("payload_json", {}),
            severity=Severity(d.get("severity", "info")),
            lineage_ref=d.get("lineage_ref", ""),
        )


def make_event(
    event_type: EventType,
    run_id: str = "",
    symbol_scope: str = "",
    payload: dict[str, Any] | None = None,
    severity: Severity = Severity.INFO,
    lineage_ref: str = "",
) -> AuditEvent:
    """快捷构建审计事件"""
    return AuditEvent(
        run_id=run_id,
        event_type=event_type,
        symbol_scope=symbol_scope,
        payload_json=payload or {},
        severity=severity,
        lineage_ref=lineage_ref,
    )
