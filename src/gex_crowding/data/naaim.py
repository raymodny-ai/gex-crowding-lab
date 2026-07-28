"""
NAAIM 情绪数据拉取模块

数据源：NAAIM Exposure Index
- 来源：National Association of Active Investment Managers
- 频率：周频（每周三发布，反映截至当周的仓位水平）
- 范围：-200% 到 +200%（负值=看空，正值=看多）
- 用途：衡量专业投资经理的方向性偏向

解析方式：从 NAAIM 官网 HTML 页面抓取历史表格数据。
"""

from __future__ import annotations

from datetime import date, datetime
from io import StringIO
from typing import Optional

import pandas as pd
import requests
from bs4 import BeautifulSoup
from loguru import logger


class NaaimFetcher:
    """NAAIM Exposure Index 数据拉取"""

    # NAAIM 历史数据页面
    URL = "https://naaim.org/programs/naaim-exposure-index/"
    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
    }

    def fetch_raw(self) -> pd.DataFrame:
        """
        从 NAAIM 官网拉取 Exposure Index 历史数据。

        Returns
        -------
        DataFrame with columns: date, naaim_raw
        - date: 发布日期（周频，通常为周三）
        - naaim_raw: Exposure Index 原始值
        """
        logger.info("Fetching NAAIM Exposure Index...")

        try:
            resp = requests.get(self.URL, headers=self.HEADERS, timeout=30)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.error(f"NAAIM fetch failed: {e}")
            return pd.DataFrame(columns=["date", "naaim_raw"])

        soup = BeautifulSoup(resp.text, "lxml")

        # 尝试从页面表格解析数据
        tables = soup.find_all("table")
        if not tables:
            logger.warning("No tables found on NAAIM page — trying CSV download")
            return self._fetch_from_csv()

        frames = []
        for table in tables:
            try:
                html = str(table)
                df = pd.read_html(StringIO(html))[0]
                if len(df.columns) >= 2:
                    frames.append(df)
            except Exception:
                continue

        if not frames:
            logger.warning("Could not parse NAAIM tables")
            return pd.DataFrame(columns=["date", "naaim_raw"])

        raw = pd.concat(frames, ignore_index=True)

        # 标准化列名（确保转为字符串）
        raw.columns = [str(c).strip().lower() for c in raw.columns]
        date_col = next((c for c in raw.columns if "date" in str(c) or "week" in str(c)), raw.columns[0])
        value_col = next(
            (c for c in raw.columns if "exposure" in str(c) or "index" in str(c) or "naaim" in str(c)),
            raw.columns[1],
        )

        result = pd.DataFrame({
            "date": pd.to_datetime(raw[date_col], errors="coerce"),
            "naaim_raw": pd.to_numeric(raw[value_col], errors="coerce"),
        }).dropna(subset=["date"])

        result = result.sort_values("date").reset_index(drop=True)
        logger.info(f"NAAIM: fetched {len(result)} weekly records "
                     f"({result['date'].min().date()} to {result['date'].max().date()})")
        return result

    def _fetch_from_csv(self) -> pd.DataFrame:
        """备选方案：尝试从已知 CSV 端点拉取"""
        csv_urls = [
            "https://naaim.org/wp-content/uploads/naaim-exposure-index.csv",
        ]
        for url in csv_urls:
            try:
                resp = requests.get(url, headers=self.HEADERS, timeout=15)
                if resp.status_code == 200:
                    df = pd.read_csv(StringIO(resp.text))
                    df.columns = [c.strip().lower() for c in df.columns]
                    return df
            except Exception:
                continue
        return pd.DataFrame(columns=["date", "naaim_raw"])

    def to_daily(
        self,
        raw: pd.DataFrame,
        target_dates: Optional[pd.DatetimeIndex] = None,
    ) -> pd.DataFrame:
        """
        将周频 NAAIM 数据前值填充到日频时间轴。

        Parameters
        ----------
        raw : fetch_raw() 返回的周频 DataFrame
        target_dates : 需要对齐的日频 DatetimeIndex（通常为交易日）

        Returns
        -------
        DataFrame with columns: trade_date, naaim_raw, crowding_source_date
        """
        if raw.empty:
            return pd.DataFrame(columns=["trade_date", "naaim_raw", "crowding_source_date"])

        raw = raw.set_index("date").sort_index()

        if target_dates is None:
            # 默认：从最早 NAAIM 日期到今天的全部交易日
            target_dates = pd.bdate_range(start=raw.index.min(), end=date.today())

        daily = pd.DataFrame(index=target_dates)
        daily["naaim_raw"] = raw["naaim_raw"].reindex(daily.index, method="ffill")

        # 记录每条数据对应的原始发布日期
        source_dates = raw["naaim_raw"].reindex(daily.index, method="ffill")
        daily["crowding_source_date"] = source_dates.index.to_series().reindex(
            daily.index, method="ffill"
        ).values

        daily = daily.reset_index().rename(columns={"index": "trade_date"})
        logger.info(f"NAAIM daily: {len(daily)} rows with ffill")
        return daily
