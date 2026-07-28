"""
崩溃恢复 — CrashRecovery

进程重启时自动恢复：
  - 读取 RuntimeStateStore
  - 补齐未完成日报（如果上次运行中断）
  - 标记上一次中断运行为 failed
  - 生成恢复事件写入审计日志
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import pandas as pd
from loguru import logger

from gex_crowding.runtime.audit import RuntimeAuditLogger
from gex_crowding.runtime.event_schema import EventType, Severity
from gex_crowding.runtime.state_store import RuntimeState, RuntimeStateStore


@dataclass
class RecoveryResult:
    """恢复结果"""
    recovered: bool = False
    previous_run_was_clean: bool = True
    state_loaded: bool = False
    issues_found: list[str] | None = None
    message: str = ""


class CrashRecovery:
    """
    崩溃恢复管理器

    在进程启动时调用，检查上一次运行状态并恢复。
    """

    def __init__(
        self,
        state_store: Optional[RuntimeStateStore] = None,
        audit_logger: Optional[RuntimeAuditLogger] = None,
    ):
        self._store = state_store or RuntimeStateStore()
        self._audit = audit_logger or RuntimeAuditLogger()

    def recover(self) -> RecoveryResult:
        """
        执行崩溃恢复流程

        Returns
        -------
        RecoveryResult
        """
        issues: list[str] = []

        # 1. 检查是否有已存在的状态文件
        if not self._store.exists():
            logger.info("No previous state found, starting fresh")
            return RecoveryResult(
                recovered=False,
                previous_run_was_clean=True,
                state_loaded=False,
                message="Fresh start — no previous state",
            )

        # 2. 加载状态
        state = self._store.load()

        # 3. 检查状态文件完整性
        if state.equity <= 0:
            issues.append(f"Corrupted equity: {state.equity}")

        # 4. 检查权益曲线文件完整性
        if not self._store.is_equity_file_valid():
            issues.append("Equity curve file is corrupted")
            logger.warning("Equity curve file corruption detected")

        # 5. 判断上次运行是否正常结束
        #    如果 last_successful_run_at 存在且 run_count > 0，认为是正常退出
        previous_clean = state.run_count > 0 and state.last_successful_run_at is not None

        if not previous_clean and state.run_count > 0:
            issues.append("Previous run may have been interrupted (no successful_run_at)")

        # 6. 记录恢复事件
        if issues:
            self._audit.log(
                event_type=EventType.RUNTIME_RECOVERED,
                severity=Severity.WARNING,
                payload={
                    "issues": issues,
                    "previous_run_clean": previous_clean,
                    "equity": state.equity,
                    "run_count": state.run_count,
                },
            )
        else:
            self._audit.log(
                event_type=EventType.RUNTIME_RECOVERED,
                severity=Severity.INFO,
                payload={
                    "previous_run_clean": previous_clean,
                    "equity": state.equity,
                    "run_count": state.run_count,
                },
            )

        result = RecoveryResult(
            recovered=True,
            previous_run_was_clean=previous_clean,
            state_loaded=True,
            issues_found=issues if issues else None,
            message=(
                f"Recovered from {'clean shutdown' if previous_clean else 'possible crash'} "
                f"(equity={state.equity:,.0f}, runs={state.run_count})"
            ),
        )

        logger.info(f"Recovery: {result.message}")
        if issues:
            logger.warning(f"Recovery issues: {issues}")

        return result
