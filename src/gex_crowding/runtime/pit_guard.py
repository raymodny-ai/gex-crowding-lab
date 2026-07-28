"""
PIT 数据守卫 — PITGuard

在进入信号层前统一检查：
  ① available_at <= decision_time
  ② 数据年龄未超 MAX_STALE_DATA_HOURS
  ③ 周频指标如果当日无新值，则只能使用上一个合法 PIT 值
  ④ 任一关键字段缺失时冻结该次信号，不允许默默降级
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd
from loguru import logger

from gex_crowding.config import MAX_STALE_DATA_HOURS


@dataclass
class PITCheckResult:
    """PIT 校验结果"""
    passed: bool = True
    issues: list[str] = field(default_factory=list)
    data_age_hours: dict[str, float] = field(default_factory=dict)
    decision_time: Optional[pd.Timestamp] = None

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "issues": self.issues,
            "data_age_hours": self.data_age_hours,
            "decision_time": self.decision_time.isoformat() if self.decision_time else None,
        }


class PITGuard:
    """
    PIT 数据守卫

    在信号管道入口统一校验数据的时间可得性和新鲜度。
    任何违规都会记录为 issue，passed=False 时禁止继续。
    """

    def __init__(self, max_stale_hours: int = MAX_STALE_DATA_HOURS):
        self._max_stale_hours = max_stale_hours

    def check(
        self,
        data: dict[str, Any],
        decision_time: Optional[pd.Timestamp] = None,
        required_fields: list[str] | None = None,
    ) -> PITCheckResult:
        """
        执行 PIT 校验

        Parameters
        ----------
        data : 数据字典，键为字段名，值为：
               - pd.Timestamp（数据可用时间）
               - dict {"value": ..., "available_at": pd.Timestamp}
               - 原始值（无 available_at 信息，将视为违规）
        decision_time : 决策时间（默认 now UTC）
        required_fields : 必须存在的字段列表

        Returns
        -------
        PITCheckResult
        """
        if decision_time is None:
            decision_time = pd.Timestamp.now(tz="UTC")

        issues: list[str] = []
        age_hours: dict[str, float] = {}

        required = required_fields or list(data.keys())

        # ① 字段缺失检查
        for field_name in required:
            if field_name not in data or data[field_name] is None:
                issues.append(f"MISSING: required field '{field_name}' is None or absent")

        # ② available_at 检查 + 新鲜度检查
        for field_name, field_data in data.items():
            if field_data is None:
                continue

            available_at = self._extract_available_at(field_data)

            if available_at is None:
                # 无时间戳信息 — 视为违规（不允许默默降级）
                issues.append(
                    f"NO_TIMESTAMP: field '{field_name}' has no available_at, "
                    f"cannot verify PIT constraint"
                )
                continue

            # available_at <= decision_time
            if available_at > decision_time:
                issues.append(
                    f"FUTURE_DATA: field '{field_name}' available_at={available_at} "
                    f"> decision_time={decision_time}"
                )

            # 新鲜度检查
            age = (decision_time - available_at).total_seconds() / 3600
            age_hours[field_name] = round(age, 2)

            if age > self._max_stale_hours:
                issues.append(
                    f"STALE_DATA: field '{field_name}' age={age:.1f}h "
                    f"> max={self._max_stale_hours}h"
                )

        passed = len(issues) == 0

        if not passed:
            logger.warning(f"PIT check FAILED: {len(issues)} issues — {issues}")
        else:
            logger.debug(f"PIT check PASSED at {decision_time}")

        return PITCheckResult(
            passed=passed,
            issues=issues,
            data_age_hours=age_hours,
            decision_time=decision_time,
        )

    def check_series(
        self,
        series: dict[str, pd.Series],
        idx: int,
        decision_time: Optional[pd.Timestamp] = None,
    ) -> PITCheckResult:
        """
        从时间序列中提取单行数据并执行 PIT 校验

        Parameters
        ----------
        series : {field_name: pd.Series}
        idx : 行索引
        decision_time : 决策时间
        """
        data = {}
        for field_name, s in series.items():
            if s is not None and idx < len(s):
                val = s.iloc[idx]
                ts = s.index[idx] if hasattr(s.index, '__getitem__') else None
                if pd.notna(val):
                    data[field_name] = {
                        "value": val,
                        "available_at": pd.Timestamp(ts) if ts is not None else None,
                    }
                else:
                    data[field_name] = None
            else:
                data[field_name] = None

        return self.check(data, decision_time=decision_time, required_fields=list(series.keys()))

    @staticmethod
    def _extract_available_at(field_data: Any) -> Optional[pd.Timestamp]:
        """从字段数据中提取 available_at 时间戳"""
        if isinstance(field_data, pd.Timestamp):
            return field_data
        if isinstance(field_data, dict) and "available_at" in field_data:
            return pd.Timestamp(field_data["available_at"])
        return None
