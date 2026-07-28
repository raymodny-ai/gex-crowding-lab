"""
数据质量校验模块

提供数据完整性、一致性、异常值检测等校验功能。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger


class DataValidator:
    """数据质量校验器"""

    def __init__(self, strict: bool = False):
        """
        Parameters
        ----------
        strict : 严格模式，校验失败时抛出异常而非仅记录警告
        """
        self.strict = strict
        self._issues: list[dict] = []

    @property
    def issues(self) -> list[dict]:
        return self._issues

    def reset(self):
        self._issues = []

    # ── GEX 数据校验 ─────────────────────────────
    def validate_gex_daily(self, df: pd.DataFrame) -> bool:
        """校验 GEX 日频数据"""
        self.reset()

        if df.empty:
            self._add_issue("gex_daily", "empty", "DataFrame is empty")
            return self._report()

        required_cols = {"symbol", "trade_date", "net_gex", "spot_price"}
        missing = required_cols - set(df.columns)
        if missing:
            self._add_issue("gex_daily", "missing_columns", f"Missing: {missing}")

        # 检查缺失值
        for col in required_cols & set(df.columns):
            null_count = df[col].isna().sum()
            if null_count > 0:
                self._add_issue(
                    "gex_daily", "null_values",
                    f"Column '{col}' has {null_count} null values",
                )

        # 检查 Net GEX 异常值（绝对值超过历史均值 10 倍）
        if "net_gex" in df.columns and len(df) > 20:
            mean_abs = df["net_gex"].abs().mean()
            outliers = df[df["net_gex"].abs() > mean_abs * 10]
            if not outliers.empty:
                self._add_issue(
                    "gex_daily", "outliers",
                    f"{len(outliers)} Net GEX outliers (>10x mean)",
                )

        # 检查日期连续性（交易日）
        if "trade_date" in df.columns and len(df) > 5:
            dates = pd.to_datetime(df["trade_date"]).sort_values()
            gaps = dates.diff().dt.days
            # 正常交易日间隔不应超过 3 天（周末 + 假日最多 3 天）
            big_gaps = gaps[gaps > 5]
            if not big_gaps.empty:
                self._add_issue(
                    "gex_daily", "date_gaps",
                    f"{len(big_gaps)} date gaps > 5 days detected",
                )

        # 检查 Spot Price 合理性
        if "spot_price" in df.columns:
            invalid_prices = df[df["spot_price"] <= 0]
            if not invalid_prices.empty:
                self._add_issue(
                    "gex_daily", "invalid_prices",
                    f"{len(invalid_prices)} rows with spot_price <= 0",
                )

        return self._report()

    # ── 情绪数据校验 ─────────────────────────────
    def validate_sentiment(self, df: pd.DataFrame) -> bool:
        """校验情绪数据"""
        self.reset()

        if df.empty:
            self._add_issue("sentiment", "empty", "DataFrame is empty")
            return self._report()

        # NAAIM 范围检查（-200 到 200）
        if "naaim_raw" in df.columns:
            out_of_range = df[
                (df["naaim_raw"] < -200) | (df["naaim_raw"] > 200)
            ]
            if not out_of_range.empty:
                self._add_issue(
                    "sentiment", "naaim_range",
                    f"{len(out_of_range)} NAAIM values outside [-200, 200]",
                )

        # AAII 百分比范围（0-100）
        for col in ["aaii_bull", "aaii_bear"]:
            if col in df.columns:
                out_of_range = df[(df[col] < 0) | (df[col] > 100)]
                if not out_of_range.empty:
                    self._add_issue(
                        "sentiment", f"{col}_range",
                        f"{len(out_of_range)} {col} values outside [0, 100]",
                    )

        # PCR 合理性检查（正常范围约 0.3-2.0）
        if "pcr_volume" in df.columns:
            extreme = df[(df["pcr_volume"] < 0.1) | (df["pcr_volume"] > 3.0)]
            if not extreme.empty:
                self._add_issue(
                    "sentiment", "pcr_extreme",
                    f"{len(extreme)} PCR values outside [0.1, 3.0]",
                )

        # Crowding Score 范围（0-100）
        if "crowding_score" in df.columns:
            out_of_range = df[
                (df["crowding_score"] < 0) | (df["crowding_score"] > 100)
            ]
            if not out_of_range.empty:
                self._add_issue(
                    "sentiment", "crowding_range",
                    f"{len(out_of_range)} crowding_score values outside [0, 100]",
                )

        return self._report()

    # ── 时间对齐校验 ─────────────────────────────
    def validate_alignment(
        self,
        gex_df: pd.DataFrame,
        sentiment_df: pd.DataFrame,
    ) -> bool:
        """校验 GEX 与情绪数据的时间对齐"""
        self.reset()

        if gex_df.empty or sentiment_df.empty:
            self._add_issue("alignment", "empty", "One or both DataFrames are empty")
            return self._report()

        gex_dates = set(pd.to_datetime(gex_df["trade_date"]).dt.date)
        sent_dates = set(pd.to_datetime(sentiment_df["trade_date"]).dt.date)

        overlap = gex_dates & sent_dates
        gex_only = gex_dates - sent_dates
        sent_only = sent_dates - gex_dates

        self._add_issue(
            "alignment", "info",
            f"Overlap: {len(overlap)}, GEX-only: {len(gex_only)}, Sent-only: {len(sent_only)}",
        )

        # 情绪数据滞后检测（最新情绪数据不应落后 GEX 超过 7 天）
        if gex_dates and sent_dates:
            latest_gex = max(gex_dates)
            latest_sent = max(sent_dates)
            lag = (latest_gex - latest_sent).days
            if lag > 7:
                self._add_issue(
                    "alignment", "stale_sentiment",
                    f"Sentiment data is {lag} days behind GEX data",
                )

        return self._report()

    # ── 数据新鲜度检查 ───────────────────────────
    def check_freshness(
        self,
        df: pd.DataFrame,
        max_stale_days: int = 3,
    ) -> bool:
        """检查数据是否足够新鲜"""
        if df.empty or "trade_date" not in df.columns:
            return False

        latest = pd.to_datetime(df["trade_date"]).max().date()
        today = date.today()
        stale_days = (today - latest).days

        if stale_days > max_stale_days:
            self._add_issue(
                "freshness", "stale",
                f"Data is {stale_days} days old (max allowed: {max_stale_days})",
            )
            return False

        logger.debug(f"Data freshness OK: {stale_days} days old")
        return True

    # ── 内部方法 ─────────────────────────────────
    def _add_issue(self, category: str, severity: str, message: str):
        issue = {"category": category, "severity": severity, "message": message}
        self._issues.append(issue)
        if severity != "info":
            logger.warning(f"[Validation] [{category}] {message}")

    def _report(self) -> bool:
        """输出校验报告，返回是否通过"""
        errors = [i for i in self._issues if i["severity"] not in ("info",)]
        passed = len(errors) == 0

        if passed:
            logger.info(f"Validation passed ({len(self._issues)} info messages)")
        elif self.strict:
            raise ValueError(f"Validation failed: {errors}")

        return passed
