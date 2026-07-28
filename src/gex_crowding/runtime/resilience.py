"""
弹性管理器 — ResilienceManager

适配无券商版的灾难恢复：
  - 网络断连、数据源失败、状态存储失败、任务崩溃 → 进入 frozen 状态
  - 冻结后只允许发告警和生成诊断报告
  - 恢复后需要显式解冻
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import pandas as pd
from loguru import logger

from gex_crowding.runtime.freeze_switch import FreezeReason, FreezeSwitch


@dataclass
class FailureRecord:
    """失败记录"""
    timestamp: pd.Timestamp
    source: str  # "data_source" / "state_store" / "pipeline" / "network"
    error_type: str
    error_message: str
    is_recovered: bool = False

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp.isoformat(),
            "source": self.source,
            "error_type": self.error_type,
            "error_message": self.error_message,
            "is_recovered": self.is_recovered,
        }


class ResilienceManager:
    """
    弹性管理器

    封装失败检测、冻结触发、恢复判断的统一流程。
    """

    def __init__(
        self,
        freeze_switch: Optional[FreezeSwitch] = None,
        max_consecutive_failures: int = 2,
    ):
        self._freeze = freeze_switch or FreezeSwitch()
        self._max_consecutive = max_consecutive_failures
        self._consecutive_failures: dict[str, int] = {}  # source → count
        self._failure_history: list[FailureRecord] = []

    @property
    def freeze_switch(self) -> FreezeSwitch:
        return self._freeze

    @property
    def failure_history(self) -> list[FailureRecord]:
        return self._failure_history

    def record_failure(
        self,
        source: str,
        error: Exception | str,
        auto_freeze: bool = True,
    ) -> bool:
        """
        记录一次失败，必要时自动冻结

        Parameters
        ----------
        source : 失败来源
        error : 异常或错误信息
        auto_freeze : 达到阈值时是否自动冻结

        Returns
        -------
        bool : 是否触发了冻结
        """
        self._consecutive_failures[source] = self._consecutive_failures.get(source, 0) + 1
        count = self._consecutive_failures[source]

        error_msg = str(error) if isinstance(error, str) else f"{type(error).__name__}: {error}"

        record = FailureRecord(
            timestamp=pd.Timestamp.now(tz="UTC"),
            source=source,
            error_type=type(error).__name__ if isinstance(error, Exception) else "str",
            error_message=error_msg,
        )
        self._failure_history.append(record)

        logger.warning(f"Failure recorded: source={source}, count={count}, error={error_msg}")

        if auto_freeze and count >= self._max_consecutive:
            reason = self._map_source_to_reason(source)
            self._freeze.freeze(
                reason=reason,
                message=f"Consecutive failures from {source}: {count} (threshold={self._max_consecutive})",
                consecutive_failures=count,
            )
            return True

        return False

    def record_success(self, source: str) -> None:
        """记录成功，重置连续失败计数"""
        self._consecutive_failures[source] = 0

    def is_operational(self) -> bool:
        """系统是否可操作（未冻结）"""
        return not self._freeze.is_frozen

    def get_status(self) -> dict[str, Any]:
        """获取弹性状态摘要"""
        return {
            "is_frozen": self._freeze.is_frozen,
            "freeze_reason": self._freeze.state.freeze_reason.value if self._freeze.state.freeze_reason else None,
            "consecutive_failures": dict(self._consecutive_failures),
            "total_failures": len(self._failure_history),
            "recent_failures": [f.to_dict() for f in self._failure_history[-5:]],
        }

    @staticmethod
    def _map_source_to_reason(source: str) -> FreezeReason:
        """将失败来源映射为冻结原因"""
        mapping = {
            "pit_guard": FreezeReason.PIT_FAILURE,
            "data_source": FreezeReason.STALE_DATA,
            "state_store": FreezeReason.STATE_CORRUPTION,
            "pipeline": FreezeReason.PIPELINE_ERROR,
            "network": FreezeReason.PIPELINE_ERROR,
        }
        return mapping.get(source, FreezeReason.PIPELINE_ERROR)
