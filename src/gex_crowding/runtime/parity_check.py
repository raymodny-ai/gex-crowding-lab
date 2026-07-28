"""
特性一致性检查器 — FeatureParityChecker

检查 runtime pipeline 与 backtest/research pipeline 在相同 PIT 输入下
是否生成相同的：
  - regime_state
  - crowding_score
  - signal_direction
  - target_weight

用途：保证"实盘逻辑 = 回测逻辑"。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np
import pandas as pd
from loguru import logger


@dataclass
class ParityResult:
    """一致性检查结果"""
    passed: bool = True
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    total_checks: int = 0
    match_count: int = 0
    mismatch_rate_pct: float = 0.0
    details: str = ""

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "mismatches": self.mismatches,
            "total_checks": self.total_checks,
            "match_count": self.match_count,
            "mismatch_rate_pct": self.mismatch_rate_pct,
            "details": self.details,
        }


class FeatureParityChecker:
    """
    特性一致性检查器

    对比 runtime 和 backtest 在相同输入下的输出是否一致。
    """

    # 允许的浮点误差
    FLOAT_TOLERANCE: float = 1e-6
    # 不一致率阈值（超过此值视为 parity 失败）
    MISMATCH_THRESHOLD_PCT: float = 1.0

    def check(
        self,
        runtime_data: pd.DataFrame,
        backtest_data: pd.DataFrame,
        key_columns: list[str] | None = None,
    ) -> ParityResult:
        """
        对比 runtime 与 backtest 数据

        Parameters
        ----------
        runtime_data : runtime 管道输出的 DataFrame（需含 date 列）
        backtest_data : backtest 管道输出的 DataFrame（需含 date 列）
        key_columns : 需要对比的列名列表（默认对比所有共同列）

        Returns
        -------
        ParityResult
        """
        if key_columns is None:
            # 取共同列（排除 date）
            common_cols = set(runtime_data.columns) & set(backtest_data.columns)
            key_columns = [c for c in common_cols if c != "date"]

        if not key_columns:
            return ParityResult(
                passed=False,
                details="No common columns to compare",
            )

        # 按日期对齐
        merged = runtime_data.merge(
            backtest_data,
            on="date",
            suffixes=("_rt", "_bt"),
            how="inner",
        )

        if merged.empty:
            return ParityResult(
                passed=False,
                details="No overlapping dates between runtime and backtest",
            )

        total_checks = len(merged)
        mismatches: list[dict[str, Any]] = []

        for col in key_columns:
            rt_col = f"{col}_rt"
            bt_col = f"{col}_bt"

            if rt_col not in merged.columns or bt_col not in merged.columns:
                # 如果列名没被后缀修改，直接比较
                if col in merged.columns:
                    continue
                mismatches.append({
                    "column": col,
                    "issue": f"Column not found in merged data (rt={rt_col}, bt={bt_col})",
                })
                continue

            for idx, row in merged.iterrows():
                rt_val = row[rt_col]
                bt_val = row[bt_col]
                date_val = row["date"]

                if not self._values_match(rt_val, bt_val):
                    mismatches.append({
                        "column": col,
                        "date": str(date_val),
                        "runtime_value": rt_val,
                        "backtest_value": bt_val,
                    })

        match_count = total_checks - len(set(m["date"] for m in mismatches if "date" in m))
        mismatch_rate = (len(set(m["date"] for m in mismatches if "date" in m)) / total_checks * 100) if total_checks > 0 else 0

        passed = mismatch_rate <= self.MISMATCH_THRESHOLD_PCT

        result = ParityResult(
            passed=passed,
            mismatches=mismatches[:50],  # 最多保留 50 条
            total_checks=total_checks,
            match_count=match_count,
            mismatch_rate_pct=round(mismatch_rate, 2),
            details=f"{len(mismatches)} field mismatches across {total_checks} days",
        )

        if passed:
            logger.info(f"Parity check PASSED: {match_count}/{total_checks} days match ({mismatch_rate:.1f}% mismatch)")
        else:
            logger.warning(f"Parity check FAILED: {mismatch_rate:.1f}% mismatch rate > {self.MISMATCH_THRESHOLD_PCT}%")

        return result

    def check_single(
        self,
        runtime_signal: dict[str, Any],
        backtest_signal: dict[str, Any],
        fields: list[str] | None = None,
    ) -> ParityResult:
        """
        对比单次信号输出

        Parameters
        ----------
        runtime_signal : runtime 单次信号 dict
        backtest_signal : backtest 单次信号 dict
        fields : 要对比的字段列表
        """
        if fields is None:
            fields = list(set(runtime_signal.keys()) & set(backtest_signal.keys()))

        mismatches = []
        for f in fields:
            rt_val = runtime_signal.get(f)
            bt_val = backtest_signal.get(f)
            if not self._values_match(rt_val, bt_val):
                mismatches.append({
                    "column": f,
                    "runtime_value": rt_val,
                    "backtest_value": bt_val,
                })

        passed = len(mismatches) == 0
        return ParityResult(
            passed=passed,
            mismatches=mismatches,
            total_checks=len(fields),
            match_count=len(fields) - len(mismatches),
            mismatch_rate_pct=round(len(mismatches) / max(len(fields), 1) * 100, 2),
        )

    def _values_match(self, rt_val: Any, bt_val: Any) -> bool:
        """判断两个值是否匹配"""
        # 空值处理
        if rt_val is None and bt_val is None:
            return True
        if rt_val is None or bt_val is None:
            return False

        # NaN 处理
        try:
            if pd.isna(rt_val) and pd.isna(bt_val):
                return True
        except (TypeError, ValueError):
            pass

        # 浮点数比较
        if isinstance(rt_val, (int, float)) and isinstance(bt_val, (int, float)):
            return abs(float(rt_val) - float(bt_val)) <= self.FLOAT_TOLERANCE

        # 字符串比较
        return str(rt_val) == str(bt_val)
