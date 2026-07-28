"""
期权链数据拉取模块

使用 yfinance 获取期权链（行权价、未平仓量、Greeks），
为 GEX 自建计算提供原始数据。

注：yfinance 的期权链不直接提供 Gamma，需用 Black-Scholes 自行估算。
"""

from __future__ import annotations

from datetime import date
from typing import Optional

import numpy as np
import pandas as pd
import yfinance as yf
from loguru import logger
from scipy.stats import norm


class OptionsChainFetcher:
    """从 Yahoo Finance 拉取期权链数据"""

    def __init__(self, symbol: str = "SPY"):
        self.symbol = symbol
        self._ticker = yf.Ticker(symbol)

    def get_spot_price(self) -> float:
        """获取标的最新价格"""
        info = self._ticker.fast_info
        price = getattr(info, "last_price", None)
        if price is None:
            hist = self._ticker.history(period="1d")
            price = float(hist["Close"].iloc[-1]) if not hist.empty else 0.0
        logger.debug(f"{self.symbol} spot price: {price:.2f}")
        return float(price)

    def get_expirations(self) -> list[str]:
        """获取可用到期日列表"""
        exps = list(self._ticker.options)
        logger.debug(f"{self.symbol} has {len(exps)} expiration dates")
        return exps

    def get_chain(
        self,
        expiration: Optional[str] = None,
        moneyness_range: float = 0.20,
    ) -> pd.DataFrame:
        """
        拉取指定到期日的期权链，过滤虚值过深的合约。

        Parameters
        ----------
        expiration : str, optional
            到期日（YYYY-MM-DD），默认最近到期日
        moneyness_range : float
            保留 Spot * (1 ± range) 范围内的行权价

        Returns
        -------
        DataFrame with columns:
            strike, call_oi, put_oi, call_volume, put_volume,
            call_iv, put_iv, call_price, put_price, expiration
        """
        if expiration is None:
            exps = self.get_expirations()
            if not exps:
                raise ValueError(f"No expirations available for {self.symbol}")
            expiration = exps[0]

        spot = self.get_spot_price()
        chain = self._ticker.option_chain(expiration)

        calls = chain.calls.rename(columns={
            "openInterest": "call_oi",
            "volume": "call_volume",
            "impliedVolatility": "call_iv",
            "lastPrice": "call_price",
        })
        puts = chain.puts.rename(columns={
            "openInterest": "put_oi",
            "volume": "put_volume",
            "impliedVolatility": "put_iv",
            "lastPrice": "put_price",
        })

        # 按 strike 合并
        merged = pd.merge(
            calls[["strike", "call_oi", "call_volume", "call_iv", "call_price"]],
            puts[["strike", "put_oi", "put_volume", "put_iv", "put_price"]],
            on="strike",
            how="outer",
        ).fillna(0)

        # 过滤 moneyness
        lower = spot * (1 - moneyness_range)
        upper = spot * (1 + moneyness_range)
        merged = merged[(merged["strike"] >= lower) & (merged["strike"] <= upper)]

        merged["expiration"] = expiration
        merged["spot"] = spot

        logger.info(
            f"Fetched chain for {self.symbol} exp={expiration}: "
            f"{len(merged)} strikes (spot={spot:.2f})"
        )
        return merged

    def get_multi_expiry_chains(
        self,
        n_expirations: int = 4,
        moneyness_range: float = 0.20,
    ) -> pd.DataFrame:
        """拉取最近 N 个到期日的期权链并合并"""
        exps = self.get_expirations()[:n_expirations]
        frames = []
        for exp in exps:
            try:
                df = self.get_chain(expiration=exp, moneyness_range=moneyness_range)
                frames.append(df)
            except Exception as e:
                logger.warning(f"Failed to fetch chain for exp={exp}: {e}")
        if not frames:
            raise RuntimeError(f"Could not fetch any chains for {self.symbol}")
        return pd.concat(frames, ignore_index=True)


# ── Black-Scholes Gamma 估算 ─────────────────────────
def bs_gamma(
    spot: float,
    strike: float,
    tte: float,
    r: float,
    sigma: float,
    option_type: str = "call",
) -> float:
    """
    用 Black-Scholes 公式估算 Gamma。

    Parameters
    ----------
    spot : 标的价格
    strike : 行权价
    tte : 到期时间（年化），若 <=0 则返回 0
    r : 无风险利率
    sigma : 隐含波动率
    option_type : "call" 或 "put"（Gamma 相同）

    Returns
    -------
    Gamma 值
    """
    if tte <= 0 or sigma <= 0 or spot <= 0 or strike <= 0:
        return 0.0

    d1 = (np.log(spot / strike) + (r + 0.5 * sigma**2) * tte) / (sigma * np.sqrt(tte))
    gamma = norm.pdf(d1) / (spot * sigma * np.sqrt(tte))
    return float(gamma)


def enrich_chain_with_gamma(
    chain: pd.DataFrame,
    risk_free_rate: float = 0.05,
    ref_date: Optional[date] = None,
) -> pd.DataFrame:
    """
    为期权链添加 call_gamma / put_gamma 列。

    利用 Black-Scholes 从 IV 反推 Gamma。
    """
    if ref_date is None:
        ref_date = date.today()

    def _calc_tte(exp_str: str) -> float:
        exp_date = date.fromisoformat(exp_str)
        return max((exp_date - ref_date).days / 365.0, 0)

    chain = chain.copy()
    chain["tte"] = chain["expiration"].apply(_calc_tte)

    chain["call_gamma"] = chain.apply(
        lambda r: bs_gamma(r["spot"], r["strike"], r["tte"], risk_free_rate, r["call_iv"]),
        axis=1,
    )
    chain["put_gamma"] = chain.apply(
        lambda r: bs_gamma(r["spot"], r["strike"], r["tte"], risk_free_rate, r["put_iv"]),
        axis=1,
    )

    chain.drop(columns=["tte"], inplace=True)
    return chain
