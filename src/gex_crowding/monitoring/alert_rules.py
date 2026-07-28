"""
告警规则定义 — AlertRules

将告警阈值规则化，避免散落在代码里。

规则：
  - 连续 2 次信号失败
  - 连续 1 次 PIT 校验失败
  - 连续 3 次数据源异常
  - parity mismatch > 1%
  - 报告生成失败
  - 数据陈旧超阈值
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AlertRule:
    """告警规则定义"""
    name: str
    description: str
    max_consecutive_failures: int  # 连续多少次触发
    level: str  # info / warning / error / critical
    auto_freeze: bool = False  # 触发后是否自动冻结


# ── 预定义规则集 ──────────────────────────────────────────

SIGNAL_FAILURE_RULE = AlertRule(
    name="signal_failure",
    description="Consecutive signal pipeline failures",
    max_consecutive_failures=2,
    level="error",
    auto_freeze=True,
)

PIT_FAILURE_RULE = AlertRule(
    name="pit_failure",
    description="PIT validation failure",
    max_consecutive_failures=1,
    level="critical",
    auto_freeze=True,
)

DATA_SOURCE_RULE = AlertRule(
    name="data_source_failure",
    description="Consecutive data source errors",
    max_consecutive_failures=3,
    level="error",
    auto_freeze=False,
)

PARITY_MISMATCH_RULE = AlertRule(
    name="parity_mismatch",
    description="Feature parity mismatch exceeds threshold",
    max_consecutive_failures=1,
    level="warning",
    auto_freeze=False,
)

REPORT_FAILURE_RULE = AlertRule(
    name="report_generation_failure",
    description="Daily report generation failed",
    max_consecutive_failures=1,
    level="warning",
    auto_freeze=False,
)

STALE_DATA_RULE = AlertRule(
    name="stale_data",
    description="Data staleness exceeds threshold",
    max_consecutive_failures=1,
    level="warning",
    auto_freeze=False,
)

# 所有规则注册表
ALL_RULES: list[AlertRule] = [
    SIGNAL_FAILURE_RULE,
    PIT_FAILURE_RULE,
    DATA_SOURCE_RULE,
    PARITY_MISMATCH_RULE,
    REPORT_FAILURE_RULE,
    STALE_DATA_RULE,
]


def get_rule(name: str) -> AlertRule | None:
    """按名称获取规则"""
    for rule in ALL_RULES:
        if rule.name == name:
            return rule
    return None
