"""
回测数据准备模块

功能：
  - 拉取 SPY / SPX OHLCV 历史数据（yfinance）
  - 拉取 VIX 历史数据
  - 计算衍生字段：
    · gap_ret        : 跳空收益 = (open - prev_close) / prev_close
    · drawdown_20d   : 20 日滚动回撤 = (close / rolling_max_20d - 1)
    · vol_of_vol_proxy: VIX 变化率 或 RV 的滚动标准差
    · rv20           : 20 日已实现波动率（年化）

设计原则：
  - SPX 用于定义 GEX regime（与 VIX、期权链天然匹配）
  - SPY 用于执行回测（可交易、分红结构清晰）
  - 保留 SPY-only 版本做鲁棒性比较
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
import yfinance as yf
from loguru import logger

from gex_crowding.config import BACKTEST_END_DATE, BACKTEST_START_DATE


@dataclass
class BacktestDataset:
    """回测数据集"""

    spy_ohlcv: pd.DataFrame     # SPY OHLCV + 衍生字段
    spx_ohlcv: Optional[pd.DataFrame]  # SPX OHLCV（可选，用于 regime 定义）
    vix: pd.Series              # VIX 收盘价
    # 快捷属性
    spy_close: pd.Series
    spx_close: Optional[pd.Series]

    @property
    def date_range(self) -> tuple:
        return (
            self.spy_ohlcv.index.min().strftime("%Y-%m-%d"),
            self.spy_ohlcv.index.max().strftime("%Y-%m-%d"),
        )

    @property
    def n_days(self) -> int:
        return len(self.spy_ohlcv)


class BacktestDataFetcher:
    """
    回测数据拉取与衍生字段计算

    Parameters
    ----------
    start_date : 回测起始日（默认 2015-01-01）
    end_date   : 回测结束日（None = 至今）
    """

    def __init__(
        self,
        start_date: str = BACKTEST_START_DATE,
        end_date: Optional[str] = BACKTEST_END_DATE,
    ):
        self.start_date = start_date
        self.end_date = end_date

    def fetch_all(self, include_spx: bool = True) -> BacktestDataset:
        """拉取完整数据集"""
        logger.info(f"Fetching SPY OHLCV from {self.start_date} ...")
        spy_ohlcv = self._fetch_ohlcv("SPY")
        spy_ohlcv = self._enrich_ohlcv(spy_ohlcv)

        logger.info("Fetching VIX data ...")
        vix = self._fetch_vix()
        # 对齐 VIX 到 SPY 索引
        vix = vix.reindex(spy_ohlcv.index).ffill()

        # 计算 VIX 衍生字段
        spy_ohlcv["vix"] = vix
        spy_ohlcv["vix_change"] = vix.pct_change()
        # vol_of_vol_proxy: VIX 变化率的 20 日滚动标准差
        spy_ohlcv["vol_of_vol_proxy"] = (
            spy_ohlcv["vix_change"]
            .rolling(20, min_periods=10)
            .std()
        )

        spx_ohlcv = None
        spx_close = None
        if include_spx:
            logger.info("Fetching SPX OHLCV (regime definition) ...")
            try:
                spx_ohlcv = self._fetch_ohlcv("^GSPC")
                spx_ohlcv = self._enrich_ohlcv(spx_ohlcv)
                # 对齐到 SPY 索引
                spx_ohlcv = spx_ohlcv.reindex(spy_ohlcv.index).ffill()
                spx_close = spx_ohlcv["close"]
            except Exception as e:
                logger.warning(f"SPX fetch failed: {e}; using SPY as fallback")
                spx_ohlcv = spy_ohlcv.copy()
                spx_close = spy_ohlcv["close"]

        logger.info(
            f"BacktestDataset ready: {len(spy_ohlcv)} trading days "
            f"from {spy_ohlcv.index[0].date()} to {spy_ohlcv.index[-1].date()}"
        )

        return BacktestDataset(
            spy_ohlcv=spy_ohlcv,
            spx_ohlcv=spx_ohlcv,
            vix=vix,
            spy_close=spy_ohlcv["close"],
            spx_close=spx_close,
        )

    def _fetch_ohlcv(self, ticker: str) -> pd.DataFrame:
        """拉取 OHLCV 数据"""
        t = yf.Ticker(ticker)
        df = t.history(start=self.start_date, end=self.end_date, auto_adjust=True)
        df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
        df.columns = [c.lower() for c in df.columns]
        df.index = pd.to_datetime(df.index).tz_localize(None)
        df = df.dropna()
        logger.info(f"  {ticker}: {len(df)} rows, {df.index[0].date()} → {df.index[-1].date()}")
        return df

    def _fetch_vix(self) -> pd.Series:
        """拉取 VIX 收盘价"""
        t = yf.Ticker("^VIX")
        df = t.history(start=self.start_date, end=self.end_date, auto_adjust=True)
        vix = df["Close"].copy()
        vix.index = pd.to_datetime(vix.index).tz_localize(None)
        vix.name = "vix"
        return vix.dropna()

    def _enrich_ohlcv(self, df: pd.DataFrame) -> pd.DataFrame:
        """添加衍生字段"""
        # gap_ret: 跳空收益
        df["gap_ret"] = df["open"] / df["close"].shift(1) - 1

        # drawdown_20d: 20 日滚动回撤
        rolling_max = df["close"].rolling(20, min_periods=1).max()
        df["drawdown_20d"] = df["close"] / rolling_max - 1

        # rv20: 20 日已实现波动率（年化）
        daily_ret = df["close"].pct_change()
        df["daily_ret"] = daily_ret
        df["rv20"] = daily_ret.rolling(20, min_periods=10).std() * np.sqrt(252)

        return df
