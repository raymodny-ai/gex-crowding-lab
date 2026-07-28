"""
PCR (Put/Call Ratio) 情绪数据拉取模块

数据源：CBOE Put/Call Ratio
- 来源：Chicago Board Options Exchange
- 频率：日频
- 指标：Volume PCR / OI PCR
- 用途：衡量市场 Put 与 Call 交易量/持仓量比率，
        高 PCR = 看空情绪（可能反转做多），低 PCR = 看多情绪（可能反转做空）

解析方式：CBOE 提供 CSV 下载端点。
"""

from __future__ import annotations

from datetime import date
from io import StringIO
from typing import Optional

import pandas as pd
import requests
from loguru import logger


class PcrFetcher:
    """CBOE Put/Call Ratio 数据拉取"""

    # CBOE 历史 PCR 数据
    CSV_URL = "https://www.cboe.com/us/options/market_statistics/daily/"
    # 备选：Yahoo Finance 的 CBOE PCR 数据
    FALLBACK_URL = "http://www.cboe.com/publish/ScheduledTask/MktData/datahouse/totalpc.csv"
    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
    }

    def fetch_raw(self) -> pd.DataFrame:
        """
        拉取 CBOE Put/Call Ratio 历史数据。

        Returns
        -------
        DataFrame with columns: date, pcr_volume, pcr_oi, call_volume, put_volume
        """
        logger.info("Fetching CBOE Put/Call Ratio...")

        # 尝试主数据源
        df = self._fetch_from_cboe()
        if df.empty:
            df = self._fetch_from_fallback()
        if df.empty:
            df = self._fetch_from_yfinance_pcr()

        return df

    def _fetch_from_cboe(self) -> pd.DataFrame:
        """从 CBOE 官方 CSV 拉取"""
        try:
            resp = requests.get(self.FALLBACK_URL, headers=self.HEADERS, timeout=30)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.warning(f"CBOE primary fetch failed: {e}")
            return pd.DataFrame()

        try:
            raw = pd.read_csv(StringIO(resp.text))
        except Exception as e:
            logger.warning(f"CBOE CSV parse failed: {e}")
            return pd.DataFrame()

        raw.columns = [c.strip().lower().replace(" ", "_") for c in raw.columns]

        date_col = next((c for c in raw.columns if "date" in c), raw.columns[0])
        pcr_col = next(
            (c for c in raw.columns if "put/call" in c or "pcr" in c or "ratio" in c),
            None,
        )

        if pcr_col is None:
            # 尝试从 put_volume / call_volume 计算
            put_col = next((c for c in raw.columns if "put" in c and "vol" in c), None)
            call_col = next((c for c in raw.columns if "call" in c and "vol" in c), None)
            if put_col and call_col:
                result = pd.DataFrame({
                    "date": pd.to_datetime(raw[date_col], errors="coerce"),
                    "put_volume": pd.to_numeric(raw[put_col], errors="coerce"),
                    "call_volume": pd.to_numeric(raw[call_col], errors="coerce"),
                })
                result["pcr_volume"] = result["put_volume"] / result["call_volume"].replace(0, float("nan"))
                result = result.dropna(subset=["date"])
                return result.sort_values("date").reset_index(drop=True)

            logger.warning(f"CBOE: could not identify PCR columns in {list(raw.columns)}")
            return pd.DataFrame()

        result = pd.DataFrame({
            "date": pd.to_datetime(raw[date_col], errors="coerce"),
            "pcr_volume": pd.to_numeric(raw[pcr_col], errors="coerce"),
        }).dropna(subset=["date"])

        return result.sort_values("date").reset_index(drop=True)

    def _fetch_from_fallback(self) -> pd.DataFrame:
        """备选：从 Yahoo Finance 的 ^PCALL 获取"""
        try:
            import yfinance as yf
            ticker = yf.Ticker("^PCALL")
            hist = ticker.history(period="5y")
            if hist.empty:
                return pd.DataFrame()
            result = pd.DataFrame({
                "date": hist.index,
                "pcr_volume": hist["Close"],
            })
            logger.info(f"PCR fallback from Yahoo: {len(result)} records")
            return result
        except Exception as e:
            logger.warning(f"PCR fallback failed: {e}")
            return pd.DataFrame()

    def _fetch_from_yfinance_pcr(self) -> pd.DataFrame:
        """最终备选：使用 SPY 期权数据自行计算 PCR"""
        try:
            import yfinance as yf
            ticker = yf.Ticker("SPY")
            exps = ticker.options[:1]
            if not exps:
                return pd.DataFrame()
            chain = ticker.option_chain(exps[0])
            total_call_vol = chain.calls["volume"].sum()
            total_put_vol = chain.puts["volume"].sum()
            pcr = total_put_vol / max(total_call_vol, 1)

            result = pd.DataFrame([{
                "date": pd.Timestamp.now().normalize(),
                "pcr_volume": pcr,
            }])
            logger.info(f"PCR self-calculated from SPY chain: {pcr:.3f}")
            return result
        except Exception as e:
            logger.warning(f"PCR self-calc failed: {e}")
            return pd.DataFrame()

    def to_daily(
        self,
        raw: pd.DataFrame,
        target_dates: Optional[pd.DatetimeIndex] = None,
    ) -> pd.DataFrame:
        """
        将 PCR 数据对齐到日频时间轴（PCR 本身可日频，但可能有缺失日）。

        Returns
        -------
        DataFrame with columns: trade_date, pcr_volume, pcr_oi
        """
        if raw.empty:
            return pd.DataFrame(columns=["trade_date", "pcr_volume", "pcr_oi"])

        raw = raw.set_index("date").sort_index()

        if target_dates is None:
            target_dates = pd.bdate_range(start=raw.index.min(), end=date.today())

        daily = pd.DataFrame(index=target_dates)
        if "pcr_volume" in raw.columns:
            daily["pcr_volume"] = raw["pcr_volume"].reindex(daily.index, method="ffill")
        if "pcr_oi" in raw.columns:
            daily["pcr_oi"] = raw["pcr_oi"].reindex(daily.index, method="ffill")

        daily = daily.reset_index().rename(columns={"index": "trade_date"})
        logger.info(f"PCR daily: {len(daily)} rows")
        return daily
