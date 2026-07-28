"""
GEX 自建计算模块

核心公式：GEX = Gamma × OpenInterest × 100 × SpotPrice² × 0.01
- Call GEX 为正（做市商持有正 Gamma）
- Put GEX 为负（做市商处于负 Gamma 对冲方向）
- Net GEX = Σ(Call GEX) + Σ(Put GEX)   [Put GEX 取负号]

Zero Gamma Flip：使 Net GEX 从正转负的标的价格临界点。
"""

from __future__ import annotations

from datetime import date
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import GEX_FORMULA_SCALE
from gex_crowding.data.options_chain import OptionsChainFetcher, enrich_chain_with_gamma


class GexCalculator:
    """GEX 计算器 — 从期权链到 Net GEX + Zero Gamma Flip"""

    def __init__(self, symbol: str = "SPY", n_expirations: int = 4):
        self.symbol = symbol
        self.n_expirations = n_expirations
        self.fetcher = OptionsChainFetcher(symbol)

    def compute(
        self,
        trade_date: Optional[date] = None,
        risk_free_rate: float = 0.05,
    ) -> dict:
        """
        完整计算流程：拉取期权链 → 估算 Gamma → 计算 GEX → 返回结果。

        Returns
        -------
        dict with keys:
            - symbol: str
            - trade_date: date
            - spot_price: float
            - net_gex: float
            - call_gex: float (总 Call GEX)
            - put_gex: float (总 Put GEX，绝对值)
            - zero_gamma_flip: float (Zero Gamma Flip 点位)
            - gamma_regime: str ("positive" / "negative")
            - by_strike: DataFrame (逐行权价明细)
        """
        if trade_date is None:
            trade_date = date.today()

        # 1. 拉取多到期日期权链
        chain = self.fetcher.get_multi_expiry_chains(n_expirations=self.n_expirations)

        # 2. 用 BS 模型估算 Gamma
        chain = enrich_chain_with_gamma(chain, risk_free_rate=risk_free_rate, ref_date=trade_date)

        # 3. 计算逐行权价 GEX
        spot = chain["spot"].iloc[0]
        chain = self._calc_strike_gex(chain, spot)

        # 4. 汇总
        total_call_gex = float(chain["call_gex_val"].sum())
        total_put_gex = float(chain["put_gex_val"].sum())  # 已取负
        net_gex = total_call_gex + total_put_gex

        # 5. Zero Gamma Flip
        zero_gamma_flip = self._find_zero_gamma_flip(chain, spot)

        regime = "positive" if net_gex >= 0 else "negative"

        # 6. 整理 by_strike 输出
        by_strike = (
            chain.groupby("strike")
            .agg({
                "call_gex_val": "sum",
                "put_gex_val": "sum",
                "call_oi": "sum",
                "put_oi": "sum",
                "call_gamma": "mean",
                "put_gamma": "mean",
            })
            .reset_index()
        )
        by_strike["net_gex"] = by_strike["call_gex_val"] + by_strike["put_gex_val"]
        by_strike.rename(columns={
            "call_gex_val": "call_gex",
            "put_gex_val": "put_gex",
        }, inplace=True)

        result = {
            "symbol": self.symbol,
            "trade_date": trade_date,
            "spot_price": spot,
            "net_gex": net_gex,
            "call_gex": total_call_gex,
            "put_gex": abs(total_put_gex),
            "zero_gamma_flip": zero_gamma_flip,
            "gamma_regime": regime,
            "by_strike": by_strike,
        }

        logger.info(
            f"[GEX] {self.symbol} {trade_date}: "
            f"Net={net_gex:,.0f} ({regime}), Flip={zero_gamma_flip:.2f}, Spot={spot:.2f}"
        )
        return result

    def _calc_strike_gex(self, chain: pd.DataFrame, spot: float) -> pd.DataFrame:
        """
        计算每行权价的 Call GEX 与 Put GEX。

        GEX = Gamma × OI × 100 × Spot² × 0.01
        Put GEX 取负值（做市商卖 Put 后为负 Gamma 敞口）
        """
        scale = 100 * spot**2 * GEX_FORMULA_SCALE

        chain = chain.copy()
        chain["call_gex_val"] = chain["call_gamma"] * chain["call_oi"] * scale
        chain["put_gex_val"] = -(chain["put_gamma"] * chain["put_oi"] * scale)

        return chain

    def _find_zero_gamma_flip(self, chain: pd.DataFrame, spot: float) -> float:
        """
        估算 Zero Gamma Flip 点位。

        方法：按 strike 聚合 Net GEX，找到累计 Net GEX 从正转负的 strike。
        简化实现：取使 call_gex 总量 = |put_gex| 总量的 strike 近似值。
        """
        by_strike = (
            chain.groupby("strike")
            .agg({"call_gex_val": "sum", "put_gex_val": "sum"})
            .reset_index()
        )
        by_strike["net"] = by_strike["call_gex_val"] + by_strike["put_gex_val"]
        by_strike = by_strike.sort_values("strike").reset_index(drop=True)

        # 累计 Net GEX
        by_strike["cum_net"] = by_strike["net"].cumsum()

        # 找 cum_net 从正变负的 strike
        sign_changes = by_strike[
            (by_strike["cum_net"].shift(1) >= 0) & (by_strike["cum_net"] < 0)
        ]

        if sign_changes.empty:
            # 没有翻转点 — 返回 NaN
            return float("nan")

        flip_strike = float(sign_changes.iloc[0]["strike"])
        return flip_strike

    def to_summary_df(self, result: dict) -> pd.DataFrame:
        """将计算结果转为日频 DataFrame（用于入库）"""
        return pd.DataFrame([{
            "symbol": result["symbol"],
            "trade_date": result["trade_date"],
            "spot_price": result["spot_price"],
            "net_gex": result["net_gex"],
            "call_gex": result["call_gex"],
            "put_gex": result["put_gex"],
            "zero_gamma_flip": result["zero_gamma_flip"],
            "gamma_regime": result["gamma_regime"],
        }])

    def to_strike_df(self, result: dict) -> pd.DataFrame:
        """将逐行权价结果转为入库 DataFrame"""
        by_strike = result["by_strike"].copy()
        by_strike["symbol"] = result["symbol"]
        by_strike["trade_date"] = result["trade_date"]
        return by_strike[
            ["symbol", "trade_date", "strike", "call_gex", "put_gex",
             "net_gex", "call_oi", "put_oi", "call_gamma", "put_gamma"]
        ]
