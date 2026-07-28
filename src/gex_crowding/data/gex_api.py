"""
付费 GEX API 封装 — Quant Data REST API

端点：/v1/options/tool/exposure-by-strike
文档：https://help.quantdata.us/en/articles/15807345

本模块为可选组件，仅在配置了 QUANTDATA_API_KEY 时可用。
用于与自建 GEX 计算结果做交叉验证。
"""

from __future__ import annotations

from datetime import date
from typing import Optional

import pandas as pd
import requests
from loguru import logger

from gex_crowding.config import QUANTDATA_API_KEY


class QuantDataGexClient:
    """Quant Data GEX API 客户端"""

    BASE_URL = "https://api.quantdata.us"
    ENDPOINT = "/v1/options/tool/exposure-by-strike"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or QUANTDATA_API_KEY
        if not self.api_key:
            raise ValueError(
                "QUANTDATA_API_KEY not configured. "
                "Set it in .env or pass api_key directly."
            )
        self._session = requests.Session()
        self._session.headers.update({"Authorization": f"Bearer {self.api_key}"})

    def get_gex_by_strike(
        self,
        symbol: str = "SPY",
        date_str: Optional[str] = None,
    ) -> pd.DataFrame:
        """
        获取指定标的、指定日期的逐行权价 GEX 数据。

        Parameters
        ----------
        symbol : 标的代码（如 SPY, SPX, QQQ）
        date_str : YYYY-MM-DD 格式，默认最新交易日

        Returns
        -------
        DataFrame with columns: strike, call_gex, put_gex, net_gex, ...
        """
        params: dict = {"symbol": symbol}
        if date_str:
            params["date"] = date_str

        try:
            resp = self._session.get(
                f"{self.BASE_URL}{self.ENDPOINT}",
                params=params,
                timeout=30,
            )
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.error(f"Quant Data API request failed: {e}")
            raise

        data = resp.json()

        # API 返回格式可能为 { "data": [...] } 或直接 [...]
        records = data.get("data", data) if isinstance(data, dict) else data
        if not records:
            logger.warning(f"No GEX data returned for {symbol}")
            return pd.DataFrame()

        df = pd.DataFrame(records)
        logger.info(f"Quant Data: fetched {len(df)} strikes for {symbol}")
        return df

    def get_net_gex_summary(
        self,
        symbol: str = "SPY",
        date_str: Optional[str] = None,
    ) -> dict:
        """
        获取 Net GEX 汇总（在逐行权价数据上聚合）。

        Returns
        -------
        dict with keys: symbol, trade_date, net_gex, call_gex, put_gex
        """
        df = self.get_gex_by_strike(symbol, date_str)
        if df.empty:
            return {}

        # 尝试适配不同的列名格式
        call_col = next((c for c in df.columns if "call" in c.lower() and "gex" in c.lower()), None)
        put_col = next((c for c in df.columns if "put" in c.lower() and "gex" in c.lower()), None)

        if call_col is None or put_col is None:
            logger.warning(f"Unexpected column format: {list(df.columns)}")
            return {}

        total_call = float(df[call_col].sum())
        total_put = float(df[put_col].sum())
        net = total_call + total_put

        trade_date_val = date_str or date.today().isoformat()

        return {
            "symbol": symbol,
            "trade_date": trade_date_val,
            "net_gex": net,
            "call_gex": total_call,
            "put_gex": total_put,
        }

    def validate_against_self(
        self,
        self_calc: dict,
        tolerance_pct: float = 15.0,
    ) -> dict:
        """
        将自建 GEX 计算结果与 Quant Data 做交叉验证。

        Parameters
        ----------
        self_calc : GexCalculator.compute() 的返回值
        tolerance_pct : 允许的偏差百分比

        Returns
        -------
        dict with validation results
        """
        trade_date = self_calc["trade_date"]
        api_data = self.get_net_gex_summary(
            self_calc["symbol"],
            date_str=trade_date.isoformat() if isinstance(trade_date, date) else str(trade_date),
        )

        if not api_data:
            return {"status": "error", "message": "Could not fetch API data for comparison"}

        self_net = self_calc["net_gex"]
        api_net = api_data["net_gex"]

        if api_net == 0:
            deviation = float("inf")
        else:
            deviation = abs(self_net - api_net) / abs(api_net) * 100

        status = "pass" if deviation <= tolerance_pct else "fail"

        result = {
            "status": status,
            "self_net_gex": self_net,
            "api_net_gex": api_net,
            "deviation_pct": round(deviation, 2),
            "tolerance_pct": tolerance_pct,
            "regime_match": (
                (self_net >= 0) == (api_net >= 0)
            ),
        }

        logger.info(
            f"[Validation] Self={self_net:,.0f} vs API={api_net:,.0f} "
            f"→ {deviation:.1f}% deviation → {status}"
        )
        return result
