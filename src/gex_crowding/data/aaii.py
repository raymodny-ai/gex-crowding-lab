"""
AAII 情绪数据拉取模块

数据源：AAII Investor Sentiment Survey
- 来源：American Association of Individual Investors
- 频率：周频（每周四发布）
- 指标：Bull / Bear / Neutral 百分比
- 用途：衡量散户情绪偏向（Bull-Bear Spread 是经典反转指标）

解析方式：AAII 提供 CSV 下载端点。
"""

from __future__ import annotations

from datetime import date
from io import StringIO
from typing import Optional

import pandas as pd
import requests
from loguru import logger


class AaiiFetcher:
    """AAII Investor Sentiment Survey 数据拉取"""

    CSV_URL = "https://www.aaii.com/files/images/Sentiment/Sentiment.xlsx"
    FALLBACK_URL = "https://www.aaii.com/sentimentsurvey"
    # stockq.org 提供 AAII 历史数据（备选）
    STOCKQ_URL = "http://www.stockq.org/economy/aaiisurvey.php"
    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
    }

    def fetch_raw(self) -> pd.DataFrame:
        """
        拉取 AAII Sentiment Survey 历史数据。

        Returns
        -------
        DataFrame with columns: date, aaii_bull, aaii_bear, aaii_neutral, aaii_bull_bear_spread
        """
        logger.info("Fetching AAII Sentiment Survey...")

        try:
            resp = requests.get(self.CSV_URL, headers=self.HEADERS, timeout=30)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.error(f"AAII fetch failed: {e}")
            return self._fetch_from_stockq()

        try:
            # AAII 提供 Excel 文件
            raw = pd.read_excel(StringIO(resp.content), engine="openpyxl")
        except Exception:
            # 尝试 CSV 格式
            try:
                raw = pd.read_csv(StringIO(resp.text))
            except Exception as e:
                logger.error(f"AAII parse failed: {e}")
                return self._fetch_from_stockq()

        # 标准化列名
        raw.columns = [c.strip().lower().replace(" ", "_") for c in raw.columns]

        # 智能匹配列
        date_col = next((c for c in raw.columns if "date" in c), raw.columns[0])
        bull_col = next((c for c in raw.columns if "bull" in c), None)
        bear_col = next((c for c in raw.columns if "bear" in c), None)
        neutral_col = next((c for c in raw.columns if "neutral" in c), None)

        if bull_col is None or bear_col is None:
            logger.warning(f"AAII: could not identify bull/bear columns in {list(raw.columns)}")
            return pd.DataFrame(columns=[
                "date", "aaii_bull", "aaii_bear", "aaii_neutral", "aaii_bull_bear_spread"
            ])

        result = pd.DataFrame({
            "date": pd.to_datetime(raw[date_col], errors="coerce"),
            "aaii_bull": pd.to_numeric(raw[bull_col], errors="coerce"),
            "aaii_bear": pd.to_numeric(raw[bear_col], errors="coerce"),
            "aaii_neutral": pd.to_numeric(raw[neutral_col], errors="coerce") if neutral_col else None,
        }).dropna(subset=["date", "aaii_bull", "aaii_bear"])

        result["aaii_bull_bear_spread"] = result["aaii_bull"] - result["aaii_bear"]
        result = result.sort_values("date").reset_index(drop=True)

        logger.info(
            f"AAII: fetched {len(result)} weekly records "
            f"({result['date'].min().date()} to {result['date'].max().date()})"
        )
        return result

    def _fetch_from_stockq(self) -> pd.DataFrame:
        """从 stockq.org 拉取 AAII 历史数据（备选方案）"""
        from bs4 import BeautifulSoup
        logger.info("AAII: trying stockq.org fallback...")
        try:
            resp = requests.get(self.STOCKQ_URL, headers=self.HEADERS, timeout=30)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.warning(f"stockq.org fetch failed: {e}")
            return pd.DataFrame(columns=[
                "date", "aaii_bull", "aaii_bear", "aaii_neutral", "aaii_bull_bear_spread"
            ])

        soup = BeautifulSoup(resp.text, "lxml")
        tables = soup.find_all("table")
        if not tables:
            logger.warning("stockq.org: no tables found")
            return pd.DataFrame(columns=[
                "date", "aaii_bull", "aaii_bear", "aaii_neutral", "aaii_bull_bear_spread"
            ])

        frames = []
        for table in tables:
            try:
                df = pd.read_html(StringIO(str(table)))[0]
                if len(df.columns) >= 4:
                    frames.append(df)
            except Exception:
                continue

        if not frames:
            return pd.DataFrame(columns=[
                "date", "aaii_bull", "aaii_bear", "aaii_neutral", "aaii_bull_bear_spread"
            ])

        raw = pd.concat(frames, ignore_index=True)
        raw.columns = [str(c).strip().lower() for c in raw.columns]

        date_col = next((c for c in raw.columns if "date" in str(c)), raw.columns[0])
        bull_col = next((c for c in raw.columns if "bull" in str(c)), raw.columns[1])
        bear_col = next((c for c in raw.columns if "bear" in str(c)), raw.columns[2])
        neutral_col = next((c for c in raw.columns if "neutral" in str(c)), None)

        result = pd.DataFrame({
            "date": pd.to_datetime(raw[date_col], errors="coerce"),
            "aaii_bull": pd.to_numeric(raw[bull_col].astype(str).str.rstrip('%'), errors="coerce"),
            "aaii_bear": pd.to_numeric(raw[bear_col].astype(str).str.rstrip('%'), errors="coerce"),
            "aaii_neutral": pd.to_numeric(
                raw[neutral_col].astype(str).str.rstrip('%'), errors="coerce"
            ) if neutral_col else None,
        }).dropna(subset=["date", "aaii_bull", "aaii_bear"])

        result["aaii_bull_bear_spread"] = result["aaii_bull"] - result["aaii_bear"]
        result = result.sort_values("date").reset_index(drop=True)

        logger.info(f"AAII (stockq): {len(result)} records")
        return result

    def to_daily(
        self,
        raw: pd.DataFrame,
        target_dates: Optional[pd.DatetimeIndex] = None,
    ) -> pd.DataFrame:
        """
        将周频 AAII 数据前值填充到日频时间轴。

        Returns
        -------
        DataFrame with columns: trade_date, aaii_bull, aaii_bear, aaii_bull_bear_spread
        """
        if raw.empty:
            return pd.DataFrame(columns=[
                "trade_date", "aaii_bull", "aaii_bear", "aaii_bull_bear_spread"
            ])

        raw = raw.set_index("date").sort_index()

        if target_dates is None:
            target_dates = pd.bdate_range(start=raw.index.min(), end=date.today())

        cols = ["aaii_bull", "aaii_bear", "aaii_bull_bear_spread"]
        daily = pd.DataFrame(index=target_dates)
        for col in cols:
            if col in raw.columns:
                daily[col] = raw[col].reindex(daily.index, method="ffill")

        daily = daily.reset_index().rename(columns={"index": "trade_date"})
        logger.info(f"AAII daily: {len(daily)} rows with ffill")
        return daily
