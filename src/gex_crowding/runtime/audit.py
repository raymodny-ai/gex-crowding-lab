"""
运行时审计日志 — RuntimeAuditLogger

将运行时事件以 append-only 方式写入审计日志。

事件类型（最小集）：
  pipeline_started / data_loaded / pit_validated / signal_generated /
  risk_capped / paper_rebalanced / report_generated / alert_sent /
  pipeline_failed / runtime_recovered / freeze_triggered / unfreeze_triggered /
  parity_checked / health_checked / stale_data_detected

存储格式：
  - data/runtime/audit_log.jsonl（每行一个 AuditEvent JSON）
  - append-only，不覆写历史事件
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from loguru import logger

from gex_crowding.config import AUDIT_LOG_ENABLED, RUN_ARTIFACT_DIR
from gex_crowding.runtime.event_schema import (
    AuditEvent,
    EventType,
    Severity,
    make_event,
)


class RuntimeAuditLogger:
    """
    运行时审计日志记录器

    所有事件 append-only 写入 JSONL 文件，同时输出到 loguru。
    """

    def __init__(
        self,
        log_dir: Optional[Path] = None,
        enabled: bool = True,
        run_id: Optional[str] = None,
    ):
        self._log_dir = log_dir or RUN_ARTIFACT_DIR
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._log_file = self._log_dir / "audit_log.jsonl"
        self._enabled = enabled and AUDIT_LOG_ENABLED
        self._run_id = run_id or str(uuid.uuid4())[:8]
        self._events: list[AuditEvent] = []  # 本次运行的事件缓冲

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def events(self) -> list[AuditEvent]:
        """本次运行产生的事件列表"""
        return self._events

    def log(
        self,
        event_type: EventType,
        symbol_scope: str = "",
        payload: dict[str, Any] | None = None,
        severity: Severity = Severity.INFO,
        lineage_ref: str = "",
    ) -> AuditEvent:
        """
        记录审计事件

        Parameters
        ----------
        event_type : 事件类型
        symbol_scope : 标的范围（如 "SPY,SPX"）
        payload : 附加数据
        severity : 严重程度
        lineage_ref : 上游事件 ID

        Returns
        -------
        AuditEvent : 创建的事件
        """
        event = make_event(
            event_type=event_type,
            run_id=self._run_id,
            symbol_scope=symbol_scope,
            payload=payload,
            severity=severity,
            lineage_ref=lineage_ref,
        )
        self._events.append(event)

        # 实时写入文件
        if self._enabled:
            self._append_to_file(event)

        # 同步输出到 loguru
        level_map = {
            Severity.DEBUG: "DEBUG",
            Severity.INFO: "INFO",
            Severity.WARNING: "WARNING",
            Severity.ERROR: "ERROR",
            Severity.CRITICAL: "CRITICAL",
        }
        log_level = level_map.get(severity, "INFO")
        logger.log(
            log_level,
            f"[AUDIT] {event_type.value} | {event.event_id[:8]} | "
            f"scope={symbol_scope} | {payload or ''}",
        )

        return event

    def _append_to_file(self, event: AuditEvent) -> None:
        """追加事件到 JSONL 文件"""
        try:
            with open(self._log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(event.to_dict(), default=str, ensure_ascii=False) + "\n")
        except IOError as e:
            logger.error(f"Failed to write audit event: {e}")

    def flush(self) -> int:
        """
        将缓冲事件全部写入文件（用于批量写入场景）

        Returns
        -------
        int : 写入的事件数量
        """
        count = 0
        if self._enabled:
            for event in self._events:
                self._append_to_file(event)
                count += 1
        return count

    def load_events(
        self,
        event_type: Optional[EventType] = None,
        since: Optional[pd.Timestamp] = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        """
        从审计日志文件加载事件

        Parameters
        ----------
        event_type : 按类型过滤
        since : 只返回此时间之后的事件
        limit : 最大返回数量

        Returns
        -------
        list[AuditEvent]
        """
        if not self._log_file.exists():
            return []

        events = []
        try:
            with open(self._log_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                        evt = AuditEvent.from_dict(d)

                        if event_type and evt.event_type != event_type:
                            continue
                        if since and evt.event_ts < since:
                            continue

                        events.append(evt)
                    except (json.JSONDecodeError, KeyError):
                        continue
        except IOError as e:
            logger.error(f"Failed to read audit log: {e}")

        # 返回最近的 limit 条
        return events[-limit:]

    def count_events(
        self,
        event_type: Optional[EventType] = None,
        since: Optional[pd.Timestamp] = None,
    ) -> int:
        """统计事件数量"""
        return len(self.load_events(event_type=event_type, since=since, limit=99999))

    def get_last_event(
        self,
        event_type: Optional[EventType] = None,
    ) -> Optional[AuditEvent]:
        """获取最近一条事件"""
        events = self.load_events(event_type=event_type, limit=1)
        return events[0] if events else None
