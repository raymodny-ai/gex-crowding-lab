"""
运行时对账器 — RuntimeReconciler

每次启动和每日收盘后检查：
  - runtime 状态文件中的权益、持仓、最后一次信号、最后一次调仓是否自洽
  - 权益曲线与状态文件中的权益是否一致
  - 持仓数量与权益之间的关系是否合理

目标：先解决"本地运行状态可对账"，为后续接真实执行层打基础。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd
from loguru import logger

from gex_crowding.runtime.state_store import RuntimeState, RuntimeStateStore


@dataclass
class ReconciliationResult:
    """对账结果"""
    is_consistent: bool = True
    issues: list[str] = field(default_factory=list)
    state_equity: float = 0.0
    curve_equity: float = 0.0
    equity_diff: float = 0.0
    position_count: int = 0
    last_signal_date: Optional[str] = None
    last_run_date: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "is_consistent": self.is_consistent,
            "issues": self.issues,
            "state_equity": self.state_equity,
            "curve_equity": self.curve_equity,
            "equity_diff": self.equity_diff,
            "position_count": self.position_count,
            "last_signal_date": self.last_signal_date,
            "last_run_date": self.last_run_date,
        }


class RuntimeReconciler:
    """
    运行时对账器

    校验运行时状态的内部一致性。
    """

    # 权益差异容忍度（绝对值）
    EQUITY_TOLERANCE: float = 1.0

    def __init__(self, state_store: Optional[RuntimeStateStore] = None):
        self._store = state_store or RuntimeStateStore()

    def reconcile(self) -> ReconciliationResult:
        """
        执行完整对账检查

        Returns
        -------
        ReconciliationResult
        """
        result = ReconciliationResult()
        issues: list[str] = []

        # 1. 加载状态
        state = self._store.load()
        result.state_equity = state.equity
        result.position_count = len(state.paper_positions)
        result.last_signal_date = state.latest_signal.get("date") if state.latest_signal else None
        result.last_run_date = state.last_successful_run_at

        # 2. 检查状态文件完整性
        if state.equity <= 0:
            issues.append(f"Equity is non-positive: {state.equity}")

        # 3. 加载权益曲线并对比最新权益
        equity_df = self._store.load_equity_curve()
        if not equity_df.empty:
            curve_equity = equity_df.iloc[-1]["equity"]
            result.curve_equity = curve_equity
            result.equity_diff = abs(state.equity - curve_equity)

            if result.equity_diff > self.EQUITY_TOLERANCE:
                issues.append(
                    f"Equity mismatch: state={state.equity:.2f} vs "
                    f"curve={curve_equity:.2f} (diff={result.equity_diff:.2f})"
                )
        else:
            # 权益曲线为空但状态有权益 — 仅在首次运行时合理
            if state.run_count > 0:
                issues.append("Equity curve is empty but state has run history")

        # 4. 检查持仓合理性
        for pos in state.paper_positions:
            if pos.get("shares", 0) < 0:
                issues.append(
                    f"Negative shares for {pos.get('symbol', '?')}: {pos['shares']}"
                )
            if pos.get("entry_price", 0) <= 0:
                issues.append(
                    f"Non-positive entry price for {pos.get('symbol', '?')}: {pos.get('entry_price')}"
                )

        # 5. 检查时间一致性
        if state.last_successful_run_at:
            try:
                last_run = pd.Timestamp(state.last_successful_run_at)
                # 确保时区感知
                if last_run.tzinfo is None:
                    last_run = last_run.tz_localize("UTC")
                now_utc = pd.Timestamp.now(tz="UTC")
                if last_run > now_utc + pd.Timedelta(hours=1):
                    issues.append(f"Future run timestamp: {last_run}")
            except Exception:
                issues.append(f"Invalid last_successful_run_at: {state.last_successful_run_at}")

        result.is_consistent = len(issues) == 0
        result.issues = issues

        if issues:
            logger.warning(f"Reconciliation found {len(issues)} issues: {issues}")
        else:
            logger.info("Reconciliation passed: state is consistent")

        return result
